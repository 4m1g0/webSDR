"""TETRA physical layer: IQ -> pi/4-DQPSK dibits -> bursts located by their training sequences."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import signal

from websdr import native

SYMBOL_RATE = 18_000
SPS = 4                           # samples per symbol after decimation
FS_WORK = SYMBOL_RATE * SPS       # 72 kHz
BURST_SYMBOLS = 255
BURST_SAMPLES = BURST_SYMBOLS * SPS

# Training sequences (EN 300 392-2 9.4.4.3), as bits
NTS1 = "1101000011101001110100"   # normal training sequence 1  (full-slot normal burst)
NTS2 = "0111101001000011011110"   # normal training sequence 2  (split-slot normal burst)
STS = "11000001100111001110100111000001100111"  # synchronisation training sequence

# Position (in dibits) of the training sequence from the start of the 510-bit burst
STS_OFFSET = 107
NTS_OFFSET_TMO = 122
NTS_OFFSET_DMO = 115


def _bits(s: str) -> np.ndarray:
    return np.array([int(c) for c in s], dtype=np.uint8)


def dibits_to_angles(bits: np.ndarray) -> np.ndarray:
    """Differential phase step per dibit: 00:+pi/4 01:+3pi/4 11:-3pi/4 10:-pi/4."""
    b0, b1 = bits[0::2], bits[1::2]
    mag = np.where(b1 == 1, 3 * np.pi / 4, np.pi / 4)
    return np.where(b0 == 1, -mag, mag)


def angles_to_bits(angles: np.ndarray) -> np.ndarray:
    out = np.empty(len(angles) * 2, dtype=np.uint8)
    out[0::2] = angles < 0
    out[1::2] = np.abs(angles) > np.pi / 2
    return out


_TEMPLATES = {name: np.exp(1j * dibits_to_angles(_bits(seq))) for name, seq in
              (("STS", STS), ("NTS1", NTS1), ("NTS2", NTS2))}
_JOINED = np.concatenate(list(_TEMPLATES.values()))        # for the C version
_LENGTHS = np.array([len(t) for t in _TEMPLATES.values()], dtype=np.int64)


def rrc_taps(beta: float = 0.35, span: int = 8, sps: int = SPS) -> np.ndarray:
    n = span * sps
    t = (np.arange(-n // 2, n // 2 + 1)) / sps
    h = np.zeros_like(t)
    for i, x in enumerate(t):
        if abs(x) < 1e-9:
            h[i] = 1 - beta + 4 * beta / np.pi
        elif abs(abs(x) - 1 / (4 * beta)) < 1e-9:
            h[i] = beta / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * beta)) +
                                        (1 - 2 / np.pi) * np.cos(np.pi / (4 * beta)))
        else:
            h[i] = (np.sin(np.pi * x * (1 - beta)) + 4 * beta * x * np.cos(np.pi * x * (1 + beta))) / \
                   (np.pi * x * (1 - (4 * beta * x) ** 2))
    return h / np.sqrt(np.sum(h ** 2))


@dataclass
class Burst:
    kind: str            # "STS" | "NTS1" | "NTS2"
    start: int           # absolute sample index (at 72 kHz) of the first dibit of the 510-bit burst
    bits: np.ndarray     # 510 bits
    quality: float       # training-sequence correlation 0..1
    freq_error_hz: float


class Frontend:
    """Stream IQ (any rate that is a multiple of 72 kHz) -> complex baseband at 72 kHz, matched filtered."""

    def __init__(self, fs: float, offset_hz: float = 0.0):
        if fs % FS_WORK:
            raise ValueError(f"sample rate must be a multiple of {FS_WORK} Hz (e.g. 1.8e6, 2.16e6, 2.88e6)")
        self.fs = fs
        self.offset_hz = offset_hz
        self.down = int(fs // FS_WORK)
        self.taps = signal.firwin(max(8 * self.down + 1, 65), 16_000, fs=fs, window=("kaiser", 7.0))
        # tail kept between blocks, rounded up to a multiple of `down` so decimation phase stays aligned
        self._tail_len = -(-(len(self.taps) - 1) // self.down) * self.down
        self._tail = np.zeros(self._tail_len, dtype=np.complex64)
        self._phase = 0.0
        self._rrc = rrc_taps()
        self._zi = np.zeros(len(self._rrc) - 1, dtype=np.complex128)

    def process(self, iq: np.ndarray) -> np.ndarray:
        n = len(iq) - len(iq) % self.down
        x = iq[:n].astype(np.complex64)
        lib = native.get("tetra")
        if self.offset_hz and lib:
            lib.tetra_mix(x.ctypes.data, n, -2 * np.pi * self._phase, -2 * np.pi * self.offset_hz / self.fs, x.ctypes.data)
        elif self.offset_hz:
            k = np.arange(n)
            x = x * np.exp(-2j * np.pi * (self._phase + self.offset_hz * k / self.fs)).astype(np.complex64)
        if self.offset_hz:
            self._phase = (self._phase + self.offset_hz * n / self.fs) % 1.0
        ext = np.concatenate([self._tail, x])
        if lib:
            y, taps = np.empty(n // self.down, dtype=np.complex64), self.taps.astype(np.float32)
            lib.tetra_decimate(ext[self._tail_len - len(taps) + 1:].ctypes.data, len(y), self.down, taps.ctypes.data, len(taps), y.ctypes.data)
        else:
            y = signal.upfirdn(self.taps, ext, up=1, down=self.down)
            first = self._tail_len // self.down
            y = y[first:first + n // self.down]
        self._tail = ext[-self._tail_len:]
        out, self._zi = signal.lfilter(self._rrc, 1.0, y, zi=self._zi)
        return out.astype(np.complex64)


class BurstFinder:
    """Accumulates 72 kHz samples and emits bursts located via training-sequence correlation.

    Detection uses |sum exp(j*(dphi - expected))|, which is invariant to a constant carrier offset, so no AFC
    loop is needed; the angle of the same sum gives the per-burst frequency error.
    """

    def __init__(self, threshold_sts: float = 0.80, threshold_nts: float = 0.90):
        self.thr = {"STS": threshold_sts, "NTS1": threshold_nts, "NTS2": threshold_nts}
        self.buf = np.zeros(0, dtype=np.complex64)
        self.buf_start = 0            # absolute sample index of buf[0]
        self._last_start = -10 ** 12  # start of the last emitted burst (de-duplication)
        self.mode_hint = "TMO"

    def feed(self, samples: np.ndarray, final: bool = False) -> list[Burst]:
        self.buf = np.concatenate([self.buf, samples])
        usable = len(self.buf) - (0 if final else 2 * BURST_SAMPLES)
        if usable < 4 * BURST_SAMPLES:
            return []
        bursts = self._search(usable)
        keep_from = max(0, usable - BURST_SAMPLES)
        self.buf = self.buf[keep_from:]
        self.buf_start += keep_from
        return bursts

    def _candidates(self, buf: np.ndarray) -> list[tuple]:
        """(metric, name, sampling phase, symbol, correlation) wherever a training sequence is recognised."""
        cands = []
        if lib := native.get("tetra"):
            names, found = list(_TEMPLATES), np.empty((4096, 6))
            buf, thr = np.ascontiguousarray(buf, dtype=np.complex64), np.array([self.thr[name] for name in names])
            n = lib.tetra_search(buf.ctypes.data, len(buf), SPS, _JOINED.ctypes.data, _LENGTHS.ctypes.data, thr.ctypes.data, len(names),
                                 found.ctypes.data, len(found))
            if n >= 0:
                return [(m, names[int(q)], int(p), int(k), complex(re, im)) for m, q, p, k, re, im in found[:n].tolist()]
        for p in range(SPS):
            s = buf[p::SPS]
            d = np.angle(s[1:] * np.conj(s[:-1]))
            e = np.exp(1j * d)
            for name, tpl in _TEMPLATES.items():
                c = signal.correlate(e, tpl, mode="valid", method="fft")
                m = np.abs(c) / len(tpl)
                idx = np.nonzero(m > self.thr[name])[0]
                for k in idx:
                    cands.append((float(m[k]), name, p, int(k), complex(c[k])))
        return cands

    def _search(self, usable: int) -> list[Burst]:
        buf = self.buf
        cands = self._candidates(buf)
        cands.sort(key=lambda c: c[:4], reverse=True)
        taken: list[int] = []
        bursts: list[Burst] = []
        for metric, name, p, k, corr in cands:
            t = k * SPS + p  # sample position of the training sequence (relative to buf)
            if any(abs(t - u) < 100 * SPS for u in taken):
                continue
            offset = STS_OFFSET if name == "STS" else (NTS_OFFSET_DMO if self.mode_hint == "DMO" else NTS_OFFSET_TMO)
            k0 = k - offset
            if k0 < 0 or (k0 + BURST_SYMBOLS + 1) * SPS + p > len(buf):
                continue  # burst not completely inside the buffer
            if k0 * SPS + p > usable:
                continue  # belongs to the next call
            taken.append(t)
            omega = float(np.angle(corr))
            s = buf[k0 * SPS + p::SPS][:BURST_SYMBOLS + 1]
            d = np.angle(s[1:] * np.conj(s[:-1]))
            if len(d) < BURST_SYMBOLS:
                continue
            d = np.angle(np.exp(1j * (d - omega)))
            start_abs = self.buf_start + k0 * SPS + p
            if abs(start_abs - self._last_start) < 100 * SPS:
                continue
            bursts.append(Burst(name, start_abs, angles_to_bits(d), metric,
                                omega * SYMBOL_RATE / (2 * np.pi)))
        bursts.sort(key=lambda b: b.start)
        for b in bursts:
            self._last_start = b.start
        return bursts


# ----------------------------------------------------------------------------------- burst field layout

def sb_bits(b: np.ndarray) -> np.ndarray:        # BSCH / SCH-S, 120 bits
    return b[94:214]


def sync_bb(b: np.ndarray) -> np.ndarray:        # AACH of a sync burst, 30 bits (TMO)
    return b[252:282]


def sync_bkn2_tmo(b: np.ndarray) -> np.ndarray:
    return b[282:498]


def sync_bkn2_dmo(b: np.ndarray) -> np.ndarray:
    return b[252:468]


def ndb_bkn1(b: np.ndarray) -> np.ndarray:
    return b[14:230]


def ndb_bb_tmo(b: np.ndarray) -> np.ndarray:
    return np.concatenate([b[230:244], b[266:282]])


def ndb_bkn2_tmo(b: np.ndarray) -> np.ndarray:
    return b[282:498]


def ndb_bkn2_dmo(b: np.ndarray) -> np.ndarray:
    return b[252:468]
