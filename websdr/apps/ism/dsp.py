"""Front end of the 433 MHz sensor app: channel filter, burst detector and OOK/FSK pulse slicers.

Chain (channel rate ~250 kS/s, like rtl_433): wideband IQ -> mix + polyphase low-pass/decimate -> DC removal ->
envelope -> *burst detector* (adaptive noise floor, squelch in dB above the floor, burst closes after `burst_gap_us`
without activity) -> for every burst two pulse trains are produced:
  * OOK: envelope sliced with a Schmitt trigger whose levels are derived from the burst itself
    (floor + 40 % / 55 % of the way to the 90th percentile of the active samples), sub-sample edge interpolation,
    glitch suppression (pulses/gaps shorter than `min_pulse_us` are removed);
  * FSK: quadrature discriminator inside the active region, sliced around the midpoint of the 5 %..95 % frequency span
    (mark = higher frequency).
The primary train is the OOK one when it has at least `min_pulses` pulses, otherwise the FSK one (`mode` can force it).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np
from scipy import signal

from .pulses import BIG_GAP_US, PulseTrain

TARGET_FS = 250_000.0
SMOOTH_N = 6                    # moving average length (samples) of the activity envelope


def pick_decimation(fs_in: float) -> int:
    return max(1, int(round(float(fs_in) / TARGET_FS)))


class ChannelFilter:
    """Stateful mix + polyphase FIR low-pass + decimation (wideband IQ -> ~250 kS/s channel IQ)."""

    def __init__(self, fs_in: float, offset_hz: float = 0.0, decim: int | None = None, cutoff_hz: float = 110e3,
                 taps_per_phase: int = 4) -> None:
        self.fs_in = float(fs_in)
        self.D = int(decim or pick_decimation(fs_in))
        self.fs_out = self.fs_in / self.D
        self.offset = float(offset_hz)
        self._phase = 0.0
        self.K = int(taps_per_phase)
        if self.D > 1:
            h = signal.firwin(self.K * self.D, min(cutoff_hz, 0.47 * self.fs_out) / (self.fs_in / 2.0), window="hamming")
            self._H = (h / h.sum()).reshape(self.K, self.D).astype(np.complex64)
            self._tail = np.zeros((self.K - 1) * self.D, dtype=np.complex64)

    def process(self, iq: np.ndarray) -> np.ndarray:
        x = np.asarray(iq, dtype=np.complex64)
        if self.offset:
            w = 2 * np.pi * self.offset / self.fs_in
            ph = self._phase + w * np.arange(len(x), dtype=np.float64)
            x = x * np.exp(-1j * ph).astype(np.complex64)
            self._phase = float((self._phase + w * len(x)) % (2 * np.pi))
        if self.D == 1:
            return x
        D, K = self.D, self.K
        b = np.concatenate((self._tail, x))
        nblk = len(b) // D
        if nblk < K:
            self._tail = b
            return np.zeros(0, dtype=np.complex64)
        nout = nblk - K + 1
        B = b[:nblk * D].reshape(nblk, D)
        y = np.zeros(nout, dtype=np.complex64)
        for k in range(K):
            y += B[k:k + nout] @ self._H[k]
        self._tail = b[nout * D:]
        return y


# ---------------------------------------------------------------------------------------------- slicing helpers

def _runs(mask: np.ndarray):
    d = np.diff(np.concatenate(([0], mask.astype(np.int8), [0])))
    return np.flatnonzero(d == 1), np.flatnonzero(d == -1)


def _hyst_edges(x: np.ndarray, lo: float, hi: float, mid: float):
    """Schmitt trigger on `x`; returns fractional rise/fall sample positions (arrays)."""
    if len(x) < 3:
        return np.zeros(0), np.zeros(0)
    s, e = _runs(x > lo)
    if not len(s):
        return np.zeros(0), np.zeros(0)
    ch = np.concatenate(([0], np.cumsum(x > hi)))
    keep = (ch[e] - ch[s]) > 0
    s, e = s[keep], e[keep]
    if not len(s):
        return np.zeros(0), np.zeros(0)
    eps = 1e-12
    i = np.maximum(s, 1)
    rise = (i - 1) + np.clip((mid - x[i - 1]) / (x[i] - x[i - 1] + eps), 0.0, 1.0)
    rise = np.where(s == 0, 0.0, rise)
    j = np.minimum(e, len(x) - 1)
    fall = (j - 1) + np.clip((x[j - 1] - mid) / (x[j - 1] - x[j] + eps), 0.0, 1.0)
    fall = np.where(e >= len(x), float(len(x)), fall)
    return rise, fall


def _clean_edges(rise: np.ndarray, fall: np.ndarray, min_gap: float, min_pulse: float):
    """Merge gaps shorter than `min_gap` and drop pulses shorter than `min_pulse` (both in samples)."""
    r, f = list(rise), list(fall)
    if not r:
        return np.zeros(0), np.zeros(0)
    mr, mf = [r[0]], [f[0]]
    for a, b in zip(r[1:], f[1:]):
        if a - mf[-1] < min_gap:
            mf[-1] = b
        else:
            mr.append(a)
            mf.append(b)
    keep = [(a, b) for a, b in zip(mr, mf) if b - a >= min_pulse]
    if not keep:
        return np.zeros(0), np.zeros(0)
    return np.array([a for a, _ in keep]), np.array([b for _, b in keep])


def _train(rise: np.ndarray, fall: np.ndarray, fs: float, fsk: bool) -> PulseTrain | None:
    if len(rise) == 0:
        return None
    us = 1e6 / fs
    pulses = (fall - rise) * us
    gaps = np.append((rise[1:] - fall[:-1]) * us, BIG_GAP_US)
    return PulseTrain(pulses, gaps, rise * us, fsk)


@dataclass
class Burst:
    id: int = 0
    t: float = 0.0                       # epoch seconds of the start of the burst
    freq_hz: float = 0.0
    fs: float = TARGET_FS
    start_sample: int = 0
    n_samples: int = 0
    ook: PulseTrain | None = None
    fsk: PulseTrain | None = None
    mode: str = "ook"
    noise_db: float = -90.0
    rssi_db: float = -90.0
    snr_db: float = 0.0
    thr_lin: float = 0.0
    trace: np.ndarray | None = None      # decimated envelope (dB) or frequency (kHz) for the plot
    trace_thr: float = 0.0
    trace_dt_us: float = 0.0
    iq: np.ndarray | None = None         # channel IQ of the burst (complex64, DC removed)
    fsk_levels: tuple = (0.0, 0.0)

    @property
    def train(self) -> PulseTrain | None:
        return self.ook if self.mode == "ook" else self.fsk

    def cu8(self) -> bytes:
        """Burst IQ as rtl_sdr style unsigned 8 bit interleaved samples (auto scaled to ~90 % of full scale)."""
        if self.iq is None or not len(self.iq):
            return b""
        pk = float(np.max(np.abs(self.iq))) or 1.0
        x = self.iq * (0.9 / pk)
        out = np.empty(2 * len(x), dtype=np.uint8)
        out[0::2] = np.clip(np.round(127.5 + 127.5 * x.real), 0, 255)
        out[1::2] = np.clip(np.round(127.5 + 127.5 * x.imag), 0, 255)
        return out.tobytes()


class BurstDetector:
    """Streaming burst detector + pulse slicer working on channel-rate IQ."""

    def __init__(self, fs: float, *, freq_hz: float = 0.0, squelch_db: float = 9.0, burst_gap_us: float = 20000.0,
                 min_pulses: int = 6, max_burst_s: float = 2.0, min_pulse_us: float = 24.0, mode: str = "auto") -> None:
        self.fs = float(fs)
        self.freq_hz = float(freq_hz)
        self.squelch_db = float(squelch_db)
        self.burst_gap_us = float(burst_gap_us)
        self.min_pulses = int(min_pulses)
        self.max_burst_s = float(max_burst_s)
        self.min_pulse_us = float(min_pulse_us)
        self.mode = mode
        self.noise: float | None = None          # smoothed envelope level of the idle channel (linear)
        self.level_db = -120.0                   # latest smoothed level (dBFS) for the meter
        self.noise_bursts = 0
        self._dc = 0j
        self._base = 0                           # absolute sample index of _buf[0]
        self._n = 0
        self._buf = np.zeros(0, dtype=np.complex64)
        self._etail = np.zeros(SMOOTH_N - 1, dtype=np.float32)
        self._cur: list[int] | None = None       # [first active sample, last active sample] (absolute)
        self._pad = max(8, int(0.002 * self.fs))
        self.t0 = time.time()                    # wall clock of sample 0 (burst times follow the sample clock)

    @property
    def noise_db(self) -> float:
        return 20.0 * math.log10(max(self.noise or 1e-6, 1e-9))

    def reset(self) -> None:
        self.noise = None
        self._buf = np.zeros(0, dtype=np.complex64)
        self._base = self._n
        self._cur = None

    def process(self, iq: np.ndarray) -> list[Burst]:
        n = len(iq)
        if n == 0:
            return []
        x = np.asarray(iq, dtype=np.complex64) - np.complex64(self._dc)
        env = np.abs(x).astype(np.float32)
        ext = np.concatenate((self._etail, env))
        c = np.concatenate(([0.0], np.cumsum(ext, dtype=np.float64)))
        sm = ((c[SMOOTH_N:] - c[:-SMOOTH_N]) / SMOOTH_N).astype(np.float32)
        self._etail = ext[-(SMOOTH_N - 1):]
        if self.noise is None:
            self.noise = max(float(np.median(sm)), 1e-6)
        thr = self.noise * 10.0 ** (self.squelch_db / 20.0)
        self.level_db = 20.0 * math.log10(max(float(sm.max()), 1e-9))
        act = np.flatnonzero(sm > thr)
        base = self._n
        self._n += n
        end_abs = self._n
        self._buf = np.concatenate((self._buf, x)) if len(self._buf) else x.copy()
        out: list[Burst] = []
        gap_n = int(self.burst_gap_us * 1e-6 * self.fs)
        max_n = int(self.max_burst_s * self.fs)
        if act.size:
            a = act + base
            brk = np.flatnonzero(np.diff(a) > gap_n)
            starts = np.concatenate(([0], brk + 1))
            ends = np.concatenate((brk, [len(a) - 1]))
            for s, e in zip(starts, ends):
                g0, g1 = int(a[s]), int(a[e])
                if self._cur is None:
                    self._cur = [g0, g1]
                elif g0 - self._cur[1] > gap_n:
                    b = self._finish(self._cur, thr)
                    if b is not None:
                        out.append(b)
                    self._cur = [g0, g1]
                else:
                    self._cur[1] = g1
        if self._cur is not None and (end_abs - self._cur[1] >= gap_n or end_abs - self._cur[0] >= max_n):
            b = self._finish(self._cur, thr)
            if b is not None:
                out.append(b)
            self._cur = None
        if self._cur is None and act.size == 0:
            self.noise = max(0.9 * self.noise + 0.1 * float(np.median(sm)), 1e-6)
            self._dc = 0.9 * self._dc + 0.1 * complex(np.mean(iq))
        keep_from = (self._cur[0] - self._pad) if self._cur is not None else end_abs - self._pad
        drop = max(0, keep_from - self._base)
        if drop:
            self._buf = self._buf[drop:]
            self._base += drop
        return out

    # ------------------------------------------------------------------ burst -> pulse trains
    def _finish(self, cur: list[int], thr: float) -> Burst | None:
        s0 = max(self._base, cur[0] - self._pad)
        s1 = min(self._base + len(self._buf), cur[1] + self._pad)
        if s1 - s0 < 16:
            return None
        iq = self._buf[s0 - self._base:s1 - self._base].copy()
        env = np.abs(iq).astype(np.float32)
        e = np.convolve(env, np.array([0.25, 0.5, 0.25], dtype=np.float32), mode="same")
        floor = float(self.noise or 1e-6)
        fs = self.fs
        ook, thr_ook = self._slice_ook(e, floor, thr, fs)
        fsk, fl = self._slice_fsk(iq, e, thr, fs)
        mode = self.mode
        if mode == "auto":
            if ook is not None and len(ook) >= self.min_pulses:
                mode = "ook"
            elif fsk is not None and len(fsk) >= self.min_pulses:
                mode = "fsk"
            else:
                self.noise_bursts += 1
                return None
        else:
            tr = ook if mode == "ook" else fsk
            if tr is None or len(tr) < self.min_pulses:
                self.noise_bursts += 1
                return None
        sel = e[e > thr]
        peak = float(np.percentile(sel, 90)) if sel.size else float(e.max())
        b = Burst(t=self.t0 + s0 / fs, freq_hz=self.freq_hz, fs=fs,
                  start_sample=int(s0), n_samples=int(len(iq)), ook=ook, fsk=fsk, mode=mode,
                  noise_db=self.noise_db, rssi_db=20 * math.log10(max(peak, 1e-9)),
                  thr_lin=thr_ook, iq=iq, fsk_levels=fl)
        b.snr_db = b.rssi_db - b.noise_db
        self._make_trace(b, e, iq)
        return b

    def _slice_ook(self, e: np.ndarray, floor: float, act_thr: float, fs: float):
        sel = e[e > act_thr]
        if sel.size < 3:
            return None, 0.0
        pk = float(np.percentile(sel, 90))
        if pk <= floor * 1.5:
            return None, 0.0
        act = np.flatnonzero(e > act_thr)
        inside = e[int(act[0]):int(act[-1]) + 1]
        if pk < 2.0 * float(np.percentile(inside, 10)):      # envelope never drops: a carrier / FSK, not OOK
            return None, 0.0
        mid = floor + 0.5 * (pk - floor)
        lo, hi = floor + 0.40 * (pk - floor), floor + 0.55 * (pk - floor)
        rise, fall = _hyst_edges(e, lo, hi, mid)
        us = fs / 1e6
        rise, fall = _clean_edges(rise, fall, self.min_pulse_us * us, self.min_pulse_us * us)
        return _train(rise, fall, fs, False), mid

    def _slice_fsk(self, iq: np.ndarray, e: np.ndarray, act_thr: float, fs: float):
        act = np.flatnonzero(e > act_thr)
        if act.size < 16:
            return None, (0.0, 0.0)
        a0, a1 = int(act[0]), int(act[-1]) + 1
        d = np.angle(iq[1:] * np.conj(iq[:-1]))
        f = np.concatenate((d, d[-1:])) * (fs / (2 * np.pi))
        f = np.convolve(f, np.ones(3, dtype=np.float32) / 3.0, mode="same")
        seg = f[a0 + 2:a1 - 2]
        if len(seg) < 16:
            return None, (0.0, 0.0)
        lo_p, hi_p = float(np.percentile(seg, 5)), float(np.percentile(seg, 95))
        span = hi_p - lo_p
        if span < 6e3:
            return None, (lo_p, hi_p)
        c = seg - seg.mean()
        m2 = float(np.mean(c * c)) + 1e-9
        bimod = (float(np.mean(c ** 3)) ** 2 / m2 ** 3 + 1.0) / (float(np.mean(c ** 4)) / m2 ** 2)
        if bimod < 0.6:                                      # frequency is not two-level: noise on a carrier
            return None, (lo_p, hi_p)
        mid = 0.5 * (lo_p + hi_p)
        rise, fall = _hyst_edges(f[a0:a1], mid - 0.15 * span, mid + 0.15 * span, mid)
        us = fs / 1e6
        rise, fall = _clean_edges(rise, fall, 8 * us, 12 * us)
        return _train(rise, fall, fs, True), (lo_p, hi_p)

    def _make_trace(self, b: Burst, e: np.ndarray, iq: np.ndarray, maxpts: int = 1200) -> None:
        n = len(e)
        blk = max(1, int(math.ceil(n / maxpts)))
        if b.mode == "fsk":
            d = np.angle(iq[1:] * np.conj(iq[:-1]))
            f = np.concatenate((d, d[-1:])) * (self.fs / (2 * np.pi)) / 1e3
            m = (n // blk) * blk
            tr = f[:m].reshape(-1, blk).mean(axis=1) if m else f
            b.trace = tr.astype(np.float32)
            b.trace_thr = 0.5 * (b.fsk_levels[0] + b.fsk_levels[1]) / 1e3
        else:
            m = (n // blk) * blk
            tr = e[:m].reshape(-1, blk).max(axis=1) if m else e
            b.trace = (20 * np.log10(np.maximum(tr, 1e-9))).astype(np.float32)
            b.trace_thr = 20 * math.log10(max(b.thr_lin, 1e-9))
        b.trace_dt_us = blk * 1e6 / self.fs
