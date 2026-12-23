"""Many LoRa channels at once, like the concentrator of a gateway: every channel and every SF is searched all the time.

* ``Channelizer``: one FFT of the capture serves all the channels (overlap-save), so another channel costs almost nothing.
* Search: every window of one symbol is multiplied by the inverse chirp and transformed, for all channels and SFs.  The energy of a
  preamble chirp ends up in one bin of 2**SF, which is what makes it visible 10 to 20 dB below the noise, where the level of the channel
  shows nothing.  It counts when 4 of 5 consecutive windows peak in the same bin (as in ``Detector``, same thresholds).
* Each preamble found gets a ``Detector`` of its own, that starts in the past, at the beginning of the preamble.  So frames in different
  channels, or with different SFs in the same channel, are received at the same time and the search never stops.
"""
from __future__ import annotations

import collections
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction

import numpy as np
from scipy import fft as sfft
from scipy import signal

from . import lorawan
from .dsp import _SCAN, _calib, _crit_chirp, _wrap, Detector

OS = 2                          # channel rate = OS * bandwidth
VOTES, NEEDED = 5, 4
BACK = 14                       # symbols before the detection that a new demodulator gets
MAX_JOBS = 24                   # demodulators at the same time
MAX_CHANNELS = 16
DIRECTIONS = ("up", "down", "both")
_POOL = ThreadPoolExecutor(max(1, min(4, (os.cpu_count() or 2) - 1)), thread_name_prefix="lora-search")


class Channelizer:
    """Wideband IQ -> (channels, samples) at ``OS * bw``; the filter is close to the one of ``ChannelFilter``."""

    N = 49152

    def __init__(self, fs, offsets, bw) -> None:
        fr = Fraction(OS * bw / float(fs)).limit_denominator(4000)
        self.up, self.down = fr.numerator, fr.denominator
        self.fs_out = float(fs) * self.up / self.down
        self.N = -(-type(self).N // self.down) * self.down
        self.M = self.N * self.up // self.down
        step = float(fs) / self.N
        fp, fstop = 0.55 * bw, 1.0 * bw                                 # stopped at the edge of what is kept, or every block would start with a click
        n, beta = signal.kaiserord(65.0, (fstop - fp) / (fs / 2.0))
        h = signal.firwin(n | 1, (fp + fstop) / 2.0, window=("kaiser", beta), fs=fs)
        self.L = -(-len(h) // self.down) * self.down                    # overlap, whole output samples
        self.hop = self.N - self.L
        H = np.fft.fft(h, self.N) * (self.up / self.down)
        self.k = np.array([int(round(o / step)) for o in offsets], np.int64)
        self.residual = np.asarray(offsets, float) - self.k * step      # tuning error left (< step / 2, some 20 Hz)
        around = np.fft.fftfreq(self.M, 1.0 / self.M).astype(np.int64)
        self._take = (self.k[:, None] + around[None, :]) % self.N
        self._H = H[around % self.N].astype(np.complex64)
        self._pend = np.zeros(self.L, np.complex64)
        self._turn = np.exp(-2j * np.pi * ((self.k * self.hop) % self.N) / self.N)
        self._phase = np.exp(2j * np.pi * ((self.k * self.L) % self.N) / self.N)

    def process(self, iq) -> np.ndarray:
        self._pend = np.concatenate([self._pend, np.asarray(iq, np.complex64)])
        out = []
        while len(self._pend) >= self.N:
            X = sfft.fft(self._pend[:self.N])
            y = sfft.ifft(X[self._take] * self._H, axis=1)[:, self.L * self.up // self.down:]
            out.append(y * self._phase[:, None].astype(np.complex64))
            self._phase = self._phase * self._turn
            self._pend = self._pend[self.hop:]
        self._phase /= np.abs(self._phase)
        return np.concatenate(out, axis=1) if out else np.zeros((len(self.k), 0), np.complex64)


class _Job:
    def __init__(self, det: Detector, ch: int, inv: bool, sf: int, start: int, iq: np.ndarray) -> None:
        self.det, self.ch, self.inv, self.sf, self.start = det, ch, inv, sf, start
        self.iq = [iq]                                                  # everything since ``start``, for the chirp view


class Gateway:
    def __init__(self, fs, center_hz, freqs, bw=125000, sfs=range(7, 13), direction="up", sync_word=None, ldro=None, t0=None) -> None:
        if direction not in DIRECTIONS:
            raise ValueError(f"direction must be one of {', '.join(DIRECTIONS)}")
        self.freqs, self.bw, self.sfs = [float(f) for f in freqs], int(bw), sorted(int(s) for s in sfs)
        self.sync_word, self.ldro, self.t0 = sync_word, ldro, t0
        self.usable = [abs(f - center_hz) + bw / 2 <= 0.485 * fs for f in self.freqs]
        self.live = [i for i, u in enumerate(self.usable) if u]         # rows of the sample array -> channel
        self.chz = Channelizer(fs, [self.freqs[i] - center_hz for i in self.live], bw) if self.live else None
        self.fs_out = self.chz.fs_out if self.chz else float(OS * bw)
        self.inv = {"up": [False], "down": [True], "both": [False, True]}[direction]
        n, u = len(self.live), len(self.live) * len(self.inv)
        self.jobs: list[_Job] = []
        self.base = self.end = 0                                        # stream position of the kept samples
        self._x = np.zeros((n, 0), np.complex64)
        self._pos = dict.fromkeys(self.sfs, 0)
        self._hit = {s: np.zeros((u, VOTES), bool) for s in self.sfs}
        self._bin = {s: np.zeros((u, VOTES)) for s in self.sfs}
        self._score = {s: np.zeros(u) for s in self.sfs}
        self.noise = np.zeros(n)
        self.busy = np.zeros(n)                                         # share of the time with a frame, about 2 s
        self.count = [0] * len(self.freqs)
        self.last: list[dict | None] = [None] * len(self.freqs)
        self._doubtful: list[tuple[int, dict]] = []
        self._recent: collections.deque = collections.deque(maxlen=64)
        self.follow = True                                              # the page shows the channel where a frame begins
        self.locked: list[tuple[int, int]] = []                         # (channel, SF) of the preambles confirmed in the last call

    # ------------------------------------------------------------ samples in, frames out
    def process(self, iq) -> list[dict]:
        self.locked = []
        if not self.live:
            return []
        y = self.chz.process(iq)
        n = y.shape[1]
        if n == 0:
            return []
        self._x = np.concatenate([self._x, y], axis=1)
        self.end += n
        self._levels(y)
        found = []
        for j in self.jobs:
            found += self._feed(j, y[j.ch])
        self.jobs = [j for j in self.jobs if j.det._state != _SCAN]
        ready = [(sf, (self.end - self._pos[sf]) // (OS << sf)) for sf in self.sfs]
        for sf, m, work in [(sf, m, _POOL.submit(self._windows, sf, m)) for sf, m in ready if m > 0]:
            found += self._vote(sf, m, *work.result())
        self.jobs = [j for j in self.jobs if j.det._state != _SCAN]
        keep = max(self.base, min(min(self._pos.values()), self.end) - (BACK + VOTES) * (OS << self.sfs[-1]))
        if keep > self.base:
            self._x = self._x[:, keep - self.base:].copy()
            self.base = keep
        active = np.zeros(len(self.live))
        for j in self.jobs:
            if j.det._lock and "syms" in j.det._lock:
                active[j.ch] = 1.0
        self.busy += (1.0 - math.exp(-n / self.fs_out / 2.0)) * (active - self.busy)
        return self._judge(found)

    def _levels(self, y: np.ndarray) -> None:
        m = max(1, y.shape[1] // 256)
        p = (y.real ** 2 + y.imag ** 2)[:, :m * 256]
        q = np.quantile(p.reshape(len(p), m, -1).mean(axis=2), 0.3, axis=1) + 1e-12     # a short frame does not raise it
        self.noise = np.where(self.noise == 0, q, np.where(q < self.noise, self.noise + 0.3 * (q - self.noise), np.minimum(q, self.noise * 1.01)))

    def _feed(self, j: _Job, x: np.ndarray) -> list[dict]:
        was = "syms" in (j.det._lock or {})
        j.iq.append(x)
        evs = j.det.process(np.conj(x) if j.inv else x)
        if not was and (evs or "syms" in (j.det._lock or {})):
            self.locked.append((self.live[j.ch], j.sf))
        for e in evs:
            c = self.live[j.ch]
            e["cfo_hz"] -= float(self.chz.residual[j.ch])
            e["iq_inverted"], e["channel"], e["_ch"] = j.inv, c, j.ch
            e["_spectra"] = j.det.last_packet_spectra
            ns = OS << j.sf
            a, b = max(j.start, e["start_sample"] - ns), min(self.end, e["end_sample"] + ns)
            e["_iq"] = (a, np.concatenate(j.iq)[a - j.start:b - j.start].copy())
        return evs

    # ------------------------------------------------------------ search
    def _windows(self, sf: int, m: int):
        """The next ``m`` windows of every channel (rows: channels, then the same ones with inverted IQ).  In a worker thread."""
        ns, i = OS << sf, self._pos[sf] - self.base
        down = np.conj(_crit_chirp(sf))
        seg = self._x[:, i:i + m * ns].reshape(-1, ns)
        parts = [self._peaks(np.conj(seg) if inv else seg, down, 1 << sf) for inv in self.inv]
        return tuple(np.concatenate([p[k] for p in parts]).reshape(-1, m) for k in (0, 1))

    def _vote(self, sf: int, m: int, ratio: np.ndarray, bins: np.ndarray) -> list[dict]:
        N, ns, pos = 1 << sf, OS << sf, self._pos[sf]
        self._pos[sf] = pos + m * ns
        thr, med = _calib(sf, OS)
        sc = self._score[sf] * math.exp(-m * ns / self.fs_out / 2.0)
        self._score[sf] = np.maximum(sc, 10 * np.log10(np.maximum(ratio.max(axis=1), 1e-9) / med))
        hit = np.concatenate([self._hit[sf], ratio > thr], axis=1)
        bins = np.concatenate([self._bin[sf], bins], axis=1)
        run = np.cumsum(hit, axis=1, dtype=np.int32)                    # hits in the VOTES windows that end in each one
        votes = run[:, VOTES:] - run[:, :-VOTES]
        out = []
        for u, i in zip(*np.nonzero((votes >= NEEDED) & hit[:, VOTES:])):
            w = slice(i + 1, i + 1 + VOTES)
            if hit[u, w].sum() < NEEDED:                                # used up by a detection just before
                continue
            b = bins[u, w][hit[u, w]]
            ref = Detector._circ_median(list(b), N)
            good = hit[u, w] & (np.abs(_wrap(bins[u, w] - ref, N)) <= 1.5)
            if good.sum() < NEEDED:
                continue
            ch, inv = int(u) % len(self.live), self.inv[int(u) // len(self.live)]
            if len(self.jobs) >= MAX_JOBS or any(j.ch == ch and j.sf == sf and j.inv == inv and j.det._state != _SCAN for j in self.jobs):
                continue
            hit[u, :i + 1 + VOTES] = False
            last = pos + int(i) * ns
            out += self._open(ch, inv, sf, last, [last - (VOTES - 1 - int(k)) * ns for k in np.flatnonzero(good)], ref)
        self._hit[sf], self._bin[sf] = hit[:, -VOTES:], bins[:, -VOTES:]
        return out

    @staticmethod
    def _peaks(seg: np.ndarray, down: np.ndarray, N: int):
        """(peak / mean of the rest, bin) of every window, with the better of the OS sampling phases."""
        rows = np.arange(len(seg))
        best = where = None
        for r in range(OS):
            Y = sfft.fft(seg[:, r::OS] * down, n=2 * N, axis=1)
            P = Y.real ** 2 + Y.imag ** 2
            k = P.argmax(axis=1)
            near = sum(P[rows, (k + d) % (2 * N)] for d in range(-3, 4))
            ra = P[rows, k] / np.maximum((P.sum(axis=1) - near) / (2 * N - 7), 1e-30)
            b = (k / 2.0 - r / OS) % N
            if best is None:
                best, where = ra, b
            else:
                where = np.where(ra > best, b, where)
                best = np.maximum(best, ra)
        return best, where

    def _open(self, ch: int, inv: bool, sf: int, last: int, hits: list[int], ref: float) -> list[dict]:
        det = Detector(self.bw, OS * self.bw, [sf], self.sync_word, freq_hz=self.freqs[self.live[ch]],
                       t0=self.t0, clock=time.time)
        det.ldro = self.ldro
        start = max(self.base, last - BACK * (OS << sf))
        det.resume(start, self.noise[ch], sf, last, hits, ref)
        j = _Job(det, ch, inv, sf, start, np.zeros(0, np.complex64))
        self.jobs.append(j)
        return self._feed(j, self._x[ch, start - self.base:].copy())

    # ------------------------------------------------------------ which frames are real
    def _judge(self, found: list[dict]) -> list[dict]:
        """A strong frame also looks a little like other SFs or channels: what overlaps with a decoded frame and has no valid header itself, or
        repeats its bytes with less signal, is a ghost.  A frame without a valid header waits until nothing else is being received there."""
        out = []
        for e in sorted(found, key=lambda e: -e["snr_db"]):
            if not (e.get("decoded") or {}).get("header_ok"):
                self._doubtful.append((e["_ch"], e))
                continue
            key = (e["sf"], e["decoded"].get("payload_hex"), e["iq_inverted"])
            if any(k == key and c != e["channel"] and abs(s - e["start_sample"]) < 2 * (OS << e["sf"]) for k, c, s, _e in self._recent):
                continue
            self._recent.append((key, e["channel"], e["start_sample"], e["end_sample"]))
            out.append(e)
        wait = []
        for ch, e in self._doubtful:
            a, b = e["start_sample"], e["end_sample"]
            if any(c == e["channel"] and s < b and a < x for _k, c, s, x in self._recent):
                continue
            if any(j.ch == ch and j.det._lock and "syms" in j.det._lock and j.det._lock["p_start"] < b for j in self.jobs):
                wait.append((ch, e))
                continue
            self._recent.append((None, e["channel"], a, b))
            out.append(e)
        self._doubtful = wait
        for e in out:
            e.pop("_ch")
            c = e["channel"]
            self.count[c] += 1
            self.last[c] = {"t": e["t"], "sf": e["sf"], "snr_db": round(e["snr_db"], 1)}
        return out

    # ------------------------------------------------------------ what the page shows
    def samples(self, c: int, n: int) -> tuple[int, np.ndarray]:
        """The last ``n`` kept samples of channel ``c`` (stream position of the first one, samples)."""
        if c not in self.live:
            return self.end, np.zeros(0, np.complex64)
        x = self._x[self.live.index(c), -n:] if n else self._x[0, :0]
        return self.end - len(x), x

    def receiving(self, c: int) -> int | None:
        """SF of the frame being received in channel ``c``."""
        return next((j.sf for j in self.jobs if self.live[j.ch] == c and "syms" in (j.det._lock or {})), None)

    def channels(self) -> list[dict]:
        out = []
        for c, f in enumerate(self.freqs):
            r = self.live.index(c) if c in self.live else None
            out.append({"freq_hz": f, "in_span": r is not None, "receiving_sf": self.receiving(c), "frames": self.count[c], "last": self.last[c],
                        "noise_db": None if r is None else round(10 * math.log10(max(self.noise[r], 1e-12)), 1),
                        "busy": 0.0 if r is None else round(float(self.busy[r]), 3)})
        return out

    def stats(self, c: int) -> dict:
        """The same as ``Detector.stats`` for one channel."""
        if c not in self.live:
            return {}
        r, n = self.live.index(c), len(self.live)
        sc = {s: round(float(self._score[s][r::n].max()), 2) for s in self.sfs}
        sf, conf = self.receiving(c), 1.0
        if sf is None:
            top = sorted(self.sfs, key=lambda s: -sc[s])
            second = sc[top[1]] if len(top) > 1 else 0.0
            conf = float(np.clip((sc[top[0]] - 3.0) / 9.0, 0, 1) * np.clip((sc[top[0]] - second) / 4.0, 0, 1))
            sf = top[0] if sc[top[0]] >= 4.0 else None
        return {"noise_db": round(10 * math.log10(max(self.noise[r], 1e-12)), 2), "activity": round(float(self.busy[r]), 3), "sf_scores": sc,
                "best_sf": sf, "sf_confidence": round(conf, 3) if sf else 0.0, "cfo_hz": None}


# ================================================================================================ channel plans
def groups() -> list[dict]:
    """Sets of 125 kHz channels that fit in one capture: ``{id, name, channels}``."""
    out = []
    for id, p in lorawan.PLANS.items():
        name = p["name"]
        if "up125" in p:
            f0, step, n = p["up125"]
            for b in range(n // 8):
                out.append({"id": f"{id}-{b + 1}", "name": f"{name} · sub-band {b + 1}", "channels": [round(f0 + (8 * b + i) * step) for i in range(8)]})
            continue
        up = sorted(p["default_up"] + p.get("channels", []))
        out.append({"id": id, "name": f"{name} · {len(up)} channels", "channels": [round(f) for f in up]})
        if id == "EU868":                               # the window for the devices' downlinks is too far away for the same capture
            out.append({"id": "EU868-RX2", "name": f"{name} · 868.1-868.5 and RX2 869.525", "channels": [868100000, 868300000, 868500000, 869525000]})
    return out


def tuning(freqs, bw, rates) -> tuple[float, int]:
    """(centre, sample rate) that take in all the channels with their edges in the flat part of the capture."""
    lo, hi = min(freqs) - bw / 2, max(freqs) + bw / 2
    need = (hi - lo) / 2
    rate = next((r for r in sorted(rates) if need <= 0.45 * r), None)
    if rate is None:
        raise ValueError(f"those channels are {(hi - lo) / 1e6:.2f} MHz apart and a capture takes in {0.9 * max(rates) / 1e6:.2f} MHz")
    center = (lo + hi) / 2
    spare = 0.45 * rate - need
    near = min(freqs, key=lambda f: abs(f - center))
    if abs(near - center) < 0.7 * bw:                   # keep the spike at the centre of the capture out of the channels if there is room
        for move in (0.8 * bw - abs(near - center), -(0.8 * bw + abs(near - center))):
            c = center + math.copysign(1.0, center - near or 1.0) * move
            if abs(c - center) <= spare and all(abs(f - c) >= 0.55 * bw for f in freqs):
                return c, rate
    return center, rate
