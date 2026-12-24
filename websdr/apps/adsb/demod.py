"""Vectorised Mode S demodulator at 2.0 MS/s (2 samples per microsecond).

Chosen sample rate: **2.0 MS/s**.  A microsecond is exactly two samples, so the 8 us preamble (pulses at 0, 1, 3.5 and
4.5 us) and the PPM bits (pulse in the first or the second half of each microsecond) map onto integer sample offsets and
no resampling is needed (2.4 MS/s would need a 5/6 polyphase resampler and gives only 2.4 samples per us).

Pipeline: |IQ| -> preamble pattern detector (vectorised over the whole block) -> bit slicing by comparing the two
half-microsecond samples -> per-candidate bytes plus the bit margins (used for soft error repair) -> `ModeSReceiver`
checks the CRC, repairs single bits (syndrome) or two low-confidence bits, filters addresses and returns decoded frames.
Processing is streaming and chunk independent: a candidate starting at absolute sample s only depends on samples
s .. s+239.
"""
from __future__ import annotations

import math
import time
from typing import NamedTuple

import numpy as np

from ... import native
from .modes import VALID_DF, decode_frame, msg_bits

FS = 2_000_000
PRE = 16                                   # preamble samples
FRAME = PRE + 2 * 112                      # samples needed after a start (112 bits)
_DF_OK = np.zeros(32, bool)
_DF_OK[list(VALID_DF)] = True
_DF_MASK = sum(1 << d for d in VALID_DF)
_BITIDX = 2 * np.arange(112)
_W5 = np.array([16, 8, 4, 2, 1])


class Candidate(NamedTuple):
    start: int                  # absolute sample index of the preamble start
    data: bytes                 # 14 bytes (only the first 7 are meaningful for short DFs)
    level: float                # mean pulse amplitude of the preamble
    margin: np.ndarray          # |a-b| per bit (112)
    half: bool = False          # found on the half-sample-shifted phase


def _half_taps() -> np.ndarray:
    """8-tap windowed-sinc interpolator evaluating a band-limited signal half a sample after x[k] (taps for x[k-3..k+4])."""
    j = np.arange(-3, 5) + 0.5
    h = np.sinc(j) * np.kaiser(8, 4.0)
    return (h / h.sum()).astype(np.float32)


_HALF = _half_taps()


def _interpolate(x: np.ndarray) -> np.ndarray:
    """``np.correlate(x, _HALF, "valid")`` for complex64 input, on the float view (about 4x faster)."""
    m, v = 2 * (len(x) - len(_HALF) + 1), x.view(np.float32)
    out = _HALF[0] * v[:m]
    t = np.empty_like(out)
    for j in range(1, len(_HALF)):
        np.multiply(v[2 * j:2 * j + m], _HALF[j], out=t)
        out += t
    return out.view(np.complex64)


HIST = 3                                   # complex history samples needed by the interpolator before a start
AHEAD = 4                                  # ... and after the last sample of a frame


class ModeSDemod:
    """Streaming candidate finder.  Two sample phases are examined: the raw samples and the points half a sample later
    (sinc-interpolated *complex* IQ, then magnitude), so a pulse that straddles two samples is seen at nearly full
    amplitude by one of them.  Candidates of both phases are returned in time order."""

    def __init__(self, min_snr: float = 1.6) -> None:
        self.min_snr = min_snr                 # mean preamble pulse / median magnitude
        self.noise = 0.0                       # running median magnitude estimate
        self.preambles = 0
        self.reset()

    def reset(self) -> None:
        self._iq = np.zeros(0, np.complex64)   # carried complex samples
        self._base = 0                         # absolute index of _iq[0]
        self._p = 0                            # next unexamined start, raw phase (absolute)
        self._h = HIST                         # next unexamined start, half phase (absolute)

    def process(self, iq: np.ndarray) -> list[Candidate]:
        x = np.concatenate((self._iq, np.asarray(iq, np.complex64))) if len(self._iq) else np.asarray(iq, np.complex64)
        base, L = self._base, len(x)
        hi_p = base + L - (FRAME - 1)                      # raw phase: starts < hi_p
        hi_h = base + L - (FRAME - 1) - AHEAD              # half phase: starts < hi_h
        if hi_h <= self._h:
            self._iq = x
            return []
        lib = native.get("adsb")
        if lib:
            x = np.ascontiguousarray(x)
            m, mid = np.empty(L, np.float32), np.zeros(L, np.float32)
            lib.adsb_mag(x.ctypes.data, L, m.ctypes.data)
            lib.adsb_half(x.ctypes.data, L - HIST - AHEAD, _HALF.ctypes.data, mid.ctypes.data + 4 * HIST)
        else:
            m, mid = np.abs(x), np.zeros(L, np.float32)
            mid[HIST:L - AHEAD] = np.abs(_interpolate(x))
        noise = float(np.median(m[::7]))
        self.noise = noise if not self.noise else 0.9 * self.noise + 0.1 * noise
        out = self._detect(m, self._p - base, hi_p - base, base, False)
        out += self._detect(mid, self._h - base, hi_h - base, base, True)
        out.sort(key=lambda c: (c.start, c.half))
        self._p, self._h = hi_p, hi_h
        keep = hi_h - HIST - base
        self._iq = x[keep:].copy()
        self._base = base + keep
        return out

    def _detect(self, m: np.ndarray, lo: int, hi: int, base: int, half: bool) -> list[Candidate]:
        n = hi - lo
        if n <= 0:
            return []
        floor = 4.0 * self.min_snr * max(self.noise, 1e-6)
        lib = native.get("adsb")
        if lib:
            st = np.empty(n // 2 + 1, np.int64)
            st = st[:lib.adsb_find(m.ctypes.data + 4 * lo, n, floor, _DF_MASK, st.ctypes.data)] + lo
            return self._read(m, st, m[st] + m[st + 2] + m[st + 7] + m[st + 9], base, half)
        p = [m[lo + k:lo + k + n] for k in range(16)]
        c = (p[0] > p[1]) & (p[1] < p[2]) & (p[2] > p[3]) & (p[3] < p[0]) & (p[4] < p[0]) & (p[5] < p[0]) & (p[6] < p[0]) \
            & (p[7] > p[8]) & (p[8] < p[9]) & (p[9] > p[6])
        s4 = p[0] + p[2] + p[7] + p[9]
        high = s4 * (1.0 / 6.0)
        c &= (p[4] < high) & (p[5] < high) & (p[11] < high) & (p[12] < high) & (p[13] < high) & (p[14] < high)
        c &= s4 > floor
        st = np.nonzero(c)[0]
        if not len(st):
            return []
        st = st + lo
        i0 = st[:, None] + PRE + _BITIDX[None, :5]       # DF prefilter from the first five bits
        df = ((m[i0] > m[i0 + 1]).astype(np.int64) * _W5).sum(axis=1)
        keep = _DF_OK[df]
        return self._read(m, st[keep], s4[st - lo][keep], base, half)

    def _read(self, m: np.ndarray, st: np.ndarray, s4: np.ndarray, base: int, half: bool) -> list[Candidate]:
        """The bits after the preambles at ``st``, whose pulses add up to ``s4``."""
        if not len(st):
            return []
        self.preambles += len(st)
        ia = st[:, None] + PRE + _BITIDX[None, :]
        a, b = m[ia], m[ia + 1]
        by = np.packbits(a > b, axis=1)
        marg = np.abs(a - b)
        lev = s4 * 0.25
        return [Candidate(base + int(s), by[i].tobytes(), float(lev[i]), marg[i], half) for i, s in enumerate(st)]


class ModeSReceiver:
    """Demodulator + decoder + counters.  ``process(iq)`` returns decoded frames (dicts, see modes.decode_frame) with
    absolute sample index ``sample``, ``rssi_dbfs`` and the wall/stream time ``t``."""

    def __init__(self, fix_bits: int = 1, min_snr: float = 1.6, known_ttl: float = 120.0, fs: int = FS) -> None:
        if fs != FS:
            raise ValueError("the Mode S demodulator needs exactly 2.0 MS/s")
        self.demod = ModeSDemod(min_snr)
        self.fix_bits = fix_bits
        self.known_ttl = known_ttl
        self.known: dict[int, float] = {}
        self.skip_until = 0
        self.t0 = time.time()
        self.processed = 0
        self.stats = {"candidates": 0, "good": 0, "bad": 0, "corrected": 0, "df": {}, "messages": 0, "cpu_s": 0.0, "samples": 0}

    def is_known(self, addr: int) -> bool:
        t = self.known.get(addr)
        return t is not None and (self._now - t) <= self.known_ttl

    def process(self, iq: np.ndarray, now: float | None = None) -> list[dict]:
        t_start = time.perf_counter()
        self._now = time.time() if now is None else now
        cands = self.demod.process(iq)
        frames: list[dict] = []
        st = self.stats
        st["candidates"] += len(cands)
        for c in cands:
            if c.start < self.skip_until:
                continue
            df = c.data[0] >> 3
            nb = msg_bits(df) // 8
            weak = None
            if self.fix_bits >= 2:
                weak = [int(i) for i in np.argsort(c.margin[:nb * 8])[:6]]
            f = decode_frame(c.data[:nb], self.is_known, self.fix_bits, weak)
            if f is None:
                st["bad"] += 1
                continue
            addr = int(f["icao"], 16)
            if f["df"] in (17, 18, 11) or f["corrected"] == 0:
                self.known[addr] = self._now
            self.skip_until = c.start + 16 + nb * 16
            f["sample"] = c.start
            f["t"] = self._now
            f["rssi_dbfs"] = 20.0 * math.log10(max(c.level, 1e-6))
            st["good"] += 1
            st["messages"] += 1
            if f["corrected"]:
                st["corrected"] += 1
            st["df"][f["df"]] = st["df"].get(f["df"], 0) + 1
            frames.append(f)
        st["samples"] += len(iq)
        st["cpu_s"] += time.perf_counter() - t_start
        if len(self.known) > 4096:
            self.known = {a: t for a, t in self.known.items() if self._now - t <= self.known_ttl}
        return frames

    def cpu_fraction(self) -> float:
        """CPU seconds spent per second of signal processed."""
        s = self.stats["samples"]
        return self.stats["cpu_s"] / (s / FS) if s else 0.0
