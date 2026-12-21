"""Pulse trains, bit utilities and pulse slicers (pulse widths in microseconds -> bit rows).

The slicers follow the conventions of rtl_433 ``src/pulse_slicer.c`` (checked against that source):
  * PWM: the pulse width carries the bit, short = 1, long = 0.
  * PPM: the gap after the pulse carries the bit, short gap = 0, long gap = 1; a gap above ``gap_limit`` ends a row.
  * Manchester "zero bit" (Oregon Scientific v2.1): a faithful port of ``pulse_slicer_manchester_zerobit``.
  * DMC (Hideki): a faithful port of ``pulse_slicer_dmc`` (short,short = 1; long = 0).
  * PCM / NRZ (FSK sensors): run lengths divided by the bit time.
A *row* is a list of 0/1 ints.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

BIG_GAP_US = 200_000.0          # gap that is appended after the last pulse of a burst


@dataclass
class PulseTrain:
    """Alternating mark/space durations: ``pulses[i]`` is a mark, ``gaps[i]`` the space after it (last gap = silence)."""
    pulses: np.ndarray
    gaps: np.ndarray
    starts: np.ndarray | None = None     # start of each pulse in us from the start of the burst buffer
    fsk: bool = False

    def __post_init__(self) -> None:
        self.pulses = np.asarray(self.pulses, dtype=np.float64)
        self.gaps = np.asarray(self.gaps, dtype=np.float64)
        if self.starts is None:
            t = np.concatenate(([0.0], np.cumsum(self.pulses + self.gaps)[:-1])) if len(self.pulses) else np.zeros(0)
            self.starts = t
        else:
            self.starts = np.asarray(self.starts, dtype=np.float64)

    def __len__(self) -> int:
        return len(self.pulses)

    @classmethod
    def from_pairs(cls, pairs, fsk: bool = False) -> "PulseTrain":
        pairs = list(pairs)
        if not pairs:
            return cls(np.zeros(0), np.zeros(0), None, fsk)
        p = [float(a) for a, _ in pairs]
        g = [float(b) for _, b in pairs]
        return cls(np.array(p), np.array(g), None, fsk)

    @property
    def duration_us(self) -> float:
        if not len(self.pulses):
            return 0.0
        return float(self.starts[-1] + self.pulses[-1])

    def inverted(self) -> "PulseTrain":
        """Swap marks and spaces (for receivers/sensors with inverted polarity)."""
        if len(self.pulses) < 2:
            return PulseTrain(np.zeros(0), np.zeros(0), None, self.fsk)
        return PulseTrain(self.gaps[:-1].copy(), np.append(self.pulses[1:-1], BIG_GAP_US), None, self.fsk)

    def to_json(self, limit: int = 2000) -> dict:
        n = min(len(self), limit)
        return {"pulses": [round(float(x), 1) for x in self.pulses[:n]],
                "gaps": [round(float(x), 1) for x in self.gaps[:n]], "n": len(self), "fsk": self.fsk}


# ---------------------------------------------------------------------------------------------- bit helpers

def bits_to_bytes(bits, start: int = 0, nbits: int | None = None) -> list[int]:
    """Pack bits MSB first (the last byte is zero padded)."""
    if nbits is None:
        nbits = len(bits) - start
    out = []
    for i in range(0, nbits, 8):
        v = 0
        for k in range(8):
            j = start + i + k
            v = (v << 1) | (bits[j] if i + k < nbits and j < len(bits) else 0)
        out.append(v)
    return out


def int_bits(value: int, n: int) -> list[int]:
    return [(int(value) >> (n - 1 - i)) & 1 for i in range(n)]


def bytes_bits(data) -> list[int]:
    out: list[int] = []
    for b in data:
        out += int_bits(b, 8)
    return out


def row_hex(bits) -> str:
    return "".join(f"{b:02x}" for b in bits_to_bytes(bits))


def row_bin(bits) -> str:
    return "".join(str(b) for b in bits)


def crc8(data, poly: int, init: int = 0) -> int:
    r = init & 0xFF
    for byte in data:
        r ^= byte
        for _ in range(8):
            r = ((r << 1) ^ poly) & 0xFF if r & 0x80 else (r << 1) & 0xFF
    return r


def parity8(x: int) -> int:
    return bin(x & 0xFF).count("1") & 1


def xor_bytes(data) -> int:
    r = 0
    for b in data:
        r ^= b
    return r


def reflect8(x: int) -> int:
    return int(f"{x & 0xFF:08b}"[::-1], 2)


def reflect4(x: int) -> int:
    return int(f"{x & 0xF:04b}"[::-1], 2)


def find_repeated_row(rows, min_repeats: int, min_bits: int) -> int:
    """Index of the first row of at least `min_bits` that appears (identically) in at least `min_repeats` rows, or -1."""
    for i, r in enumerate(rows):
        if len(r) >= min_bits and sum(1 for q in rows if q == r) >= min_repeats:
            return i
    return -1


def search_bits(bits, pattern, start: int = 0) -> int:
    """Index of the first occurrence of `pattern` (list of bits) at or after `start`, or -1."""
    n, m = len(bits), len(pattern)
    for i in range(start, n - m + 1):
        if bits[i:i + m] == pattern:
            return i
    return -1


# ---------------------------------------------------------------------------------------------- slicers

def _clean(rows):
    return [r for r in rows if r]


def slice_pwm(tr: PulseTrain, short: float, long: float, gap_limit: float = 0.0, reset: float = 0.0,
              tol: float = 0.0) -> list[list[int]]:
    rows: list[list[int]] = [[]]
    thr = (short + long) / 2.0
    for p, g in zip(tr.pulses, tr.gaps):
        if tol > 0:
            if short - tol < p < short + tol:
                rows[-1].append(1)
            elif long - tol < p < long + tol:
                rows[-1].append(0)
            else:
                rows.append([])
        else:
            if p <= 0.0:
                continue
            rows[-1].append(1 if p < thr else 0)
        if (gap_limit > 0 and g > gap_limit) or (reset > 0 and g > reset):
            rows.append([])
    return _clean(rows)


def slice_ppm(tr: PulseTrain, short: float, long: float, gap_limit: float = 0.0, reset: float = 0.0,
              tol: float = 0.0) -> list[list[int]]:
    rows: list[list[int]] = [[]]
    thr = (short + long) / 2.0
    one_u = gap_limit if gap_limit > 0 else reset
    for g in tr.gaps:
        if tol > 0:
            if short - tol < g < short + tol:
                rows[-1].append(0)
            elif long - tol < g < long + tol:
                rows[-1].append(1)
            else:
                rows.append([])
        else:
            if g < thr:
                rows[-1].append(0)
            elif one_u <= 0 or g < one_u:
                rows[-1].append(1)
            else:
                rows.append([])
    return _clean(rows)


def slice_manchester_zerobit(tr: PulseTrain, short: float, reset: float, tol: float = 0.0) -> list[list[int]]:
    """Port of rtl_433 pulse_slicer_manchester_zerobit (the first rising edge counts as a 0 bit)."""
    rows: list[list[int]] = []
    bits = [0]
    tsl = 0.0
    n = len(tr)
    for i in range(n):
        p, g = tr.pulses[i], tr.gaps[i]
        if tol > 0 and (p < short - tol or p > short * 2 + tol or g < short - tol or g > short * 2 + tol):
            if short * 1.5 < p <= short * 2 + tol:
                bits.append(1)
            rows.append(bits)
            bits = [0]
            tsl = 0.0
        elif p + tsl > short * 1.5:
            bits.append(1)
            tsl = 0.0
        else:
            tsl += p
        if i == n - 1 or g > reset:
            rows.append(bits)
            bits = [0]
            tsl = 0.0
        elif g + tsl > short * 1.5:
            bits.append(0)
            tsl = 0.0
        else:
            tsl += g
    return [r for r in rows if len(r) > 1]


def slice_dmc(tr: PulseTrain, short: float, long: float, reset: float, tol: float) -> list[list[int]]:
    """Port of rtl_433 pulse_slicer_dmc (short+short = 1, long = 0)."""
    syms: list[float] = []
    for p, g in zip(tr.pulses, tr.gaps):
        syms += [p, g]
    rows: list[list[int]] = []
    bits: list[int] = []
    n, N = 0, len(syms)
    while n < N:
        s = syms[n]
        if abs(s - short) < tol:
            bits.append(1)
            if n + 1 < N:
                n += 1
                nxt = syms[n]
            else:
                nxt = 0.0
            if abs(nxt - short) > tol:
                if nxt >= reset - tol:
                    n -= 1
                elif bits:
                    rows.append(bits)
                    bits = []
        elif abs(s - long) < tol:
            bits.append(0)
        elif s >= reset - tol and bits:
            rows.append(bits)
            bits = []
        n += 1
    if bits:
        rows.append(bits)
    return rows


def slice_pcm(tr: PulseTrain, bit_us: float, max_run_bits: int = 64) -> list[list[int]]:
    """NRZ run-length slicer: marks are 1s, spaces are 0s, every run is rounded to a number of bit times."""
    bits: list[int] = []
    for p, g in zip(tr.pulses, tr.gaps):
        bits += [1] * max(1, min(max_run_bits, int(round(p / bit_us))))
        if g < BIG_GAP_US * 0.5:
            bits += [0] * max(1, min(max_run_bits, int(round(g / bit_us))))
    return [bits] if bits else []
