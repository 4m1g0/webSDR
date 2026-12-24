"""TETRA channel coding (EN 300 392-2 clause 8), receive side plus matching encoders.

Ported from the MIT-licensed SDR-Tetra-Plugin (vgpastor) decoder; the encoders exist so the
whole receive chain can be tested without hardware.

All bit arrays are numpy uint8 vectors holding 0/1.
"""
from __future__ import annotations

import numpy as np

from websdr import native

from ._rm3014_data import G_ROWS

# --------------------------------------------------------------------------- scrambler

_SCRAMBLER_POLY = 0xDB710641
DEFAULT_SCRAMBLER_INIT = 3


def scrambler_sequence(init: int, length: int) -> np.ndarray:
    """Scrambling bit sequence (type-4 <-> type-5). XOR it onto the bits; the operation is symmetric."""
    seq = init & 0xFFFFFFFF
    out = np.empty(length, dtype=np.uint8)
    for i in range(length):
        bit = bin(seq & _SCRAMBLER_POLY).count("1") & 1
        seq = (seq >> 1) | (bit << 31)
        out[i] = bit
    return out


def scramble(bits: np.ndarray, init: int) -> np.ndarray:
    if (lib := native.get("tetra")) and bits.dtype == np.uint8:
        x, out = np.ascontiguousarray(bits), np.empty(len(bits), dtype=np.uint8)
        lib.tetra_scramble(x.ctypes.data, len(x), init & 0xFFFFFFFF, out.ctypes.data)
        return out
    return bits ^ scrambler_sequence(init, len(bits))


def scrambler_init_tmo(mcc: int, mnc: int, colour: int) -> int:
    return ((mcc & 0x3FF) << 22) | ((mnc & 0x3FFF) << 8) | ((colour & 0x3F) << 2) | 3


def scrambler_init_dmo(mnc: int, source_address: int) -> int:
    return ((mnc & 0x3F) << 26) | ((source_address & 0xFFFFFF) << 2) | 3


# --------------------------------------------------------------------------- interleaver

def interleave_indices(n: int, a: int) -> np.ndarray:
    i = np.arange(1, n + 1, dtype=np.int64)
    return (1 + (a * i) % n) - 1


def deinterleave(bits: np.ndarray, a: int) -> np.ndarray:
    """EN 300 392-2 8.2.4.1: out[i-1] = in[k-1], k = 1 + (a*i mod K)."""
    return bits[interleave_indices(len(bits), a)]


def interleave(bits: np.ndarray, a: int) -> np.ndarray:
    out = np.empty_like(bits)
    out[interleave_indices(len(bits), a)] = bits
    return out


# --------------------------------------------------------------------------- puncturing (rate 2/3)

_P_2_3 = (0, 1, 2, 5)  # 1-based table P[i], period t=3 -> 8 mother bits


def _punct_positions(n_punctured: int) -> np.ndarray:
    """Index (0-based) in the rate-1/4 mother stream of every transmitted bit."""
    pos = np.empty(n_punctured, dtype=np.int64)
    for i in range(1, n_punctured + 1):
        blk = (i - 1) // 3
        pos[i - 1] = 8 * blk + _P_2_3[i - 3 * blk] - 1
    return pos


def depuncture_2_3(bits: np.ndarray) -> np.ndarray:
    """Soft mother-code stream (-1/+1, 0 = erased) of length len(bits)*8/3."""
    out = np.zeros(len(bits) * 8 // 3, dtype=np.int8)
    out[_punct_positions(len(bits))] = np.where(bits == 0, -1, 1)
    return out


def puncture_2_3(mother: np.ndarray, n_punctured: int) -> np.ndarray:
    return mother[_punct_positions(n_punctured)]


# --------------------------------------------------------------------------- RCPC mother code

# 5-bit register, newest input in bit 4, oldest in bit 0.
# G1=1+D+D^4  G2=1+D^2+D^3+D^4  G3=1+D+D^2+D^4  G4=1+D+D^3+D^4
_TAPS = (0b11001, 0b10111, 0b11101, 0b11011)
_PARITY = np.array([bin(i).count("1") & 1 for i in range(32)], dtype=np.int8)
# _OUT[state] = four coded bits (as -1/+1) produced when the register becomes `state`
_OUT = np.array([[1 if _PARITY[s & t] else -1 for t in _TAPS] for s in range(32)], dtype=np.int8)
_NS = np.arange(32)
_PRED0 = 2 * (_NS & 15)       # two possible predecessors of each state
_PRED1 = _PRED0 + 1


def conv_encode(bits: np.ndarray) -> np.ndarray:
    """Rate-1/4 mother code (no tail added: caller appends the 4 zero tail bits)."""
    state = 0
    out = np.empty(len(bits) * 4, dtype=np.uint8)
    for i, b in enumerate(bits):
        state = (state >> 1) | (int(b) << 4)
        out[4 * i:4 * i + 4] = (_OUT[state] > 0)
    return out


def viterbi_decode(soft: np.ndarray) -> tuple[np.ndarray, float]:
    """Hard-output Viterbi over the soft (-1/0/+1) mother stream; returns (bits incl. tail, error ratio %)."""
    steps = len(soft) // 4
    r = soft[: steps * 4].reshape(steps, 4).astype(np.int16)
    # branch cost for every (step, state): sum |out - r| ; erasures (0) cost 1 per bit regardless
    cost = np.abs(_OUT[None, :, :].astype(np.int16) - r[:, None, :]).sum(axis=2)
    big = 10 ** 6
    pm = np.full(32, big, dtype=np.int32)
    pm[0] = 0
    back = np.empty((steps, 32), dtype=np.uint8)
    for t in range(steps):
        c0 = pm[_PRED0] + cost[t]
        c1 = pm[_PRED1] + cost[t]
        take1 = c1 < c0
        back[t] = take1
        pm = np.where(take1, c1, c0)
    # The 4 tail zeros clear the 4-bit memory (register bits 4..1); bit 0 still holds the last info bit.
    state = 0 if pm[0] <= pm[1] else 1
    bits = np.empty(steps, dtype=np.uint8)
    for t in range(steps - 1, -1, -1):
        bits[t] = state >> 4
        state = (2 * (state & 15)) + back[t, state]
    erased = int((soft == 0).sum())
    total = len(soft) - erased
    metric = int(min(pm[0], pm[1]))
    # Each erasure always costs 1 and is not a real error, subtract them from the distance.
    ber = max(0, metric - erased) / max(total, 1) * 100.0
    return bits, ber


# --------------------------------------------------------------------------- CRC-16 (CCITT, reflected)

_CRC_POLY = 0x8408
_CRC_GOOD = 0xF0B8


def crc16_residue(bits: np.ndarray) -> int:
    crc = 0xFFFF
    for b in bits:
        x = (int(b) ^ crc) & 1
        crc >>= 1
        if x:
            crc ^= _CRC_POLY
    return crc


def crc16_ok(bits: np.ndarray) -> bool:
    return crc16_residue(bits) == _CRC_GOOD


def crc16_append(bits: np.ndarray) -> np.ndarray:
    """Append the 16 FCS bits (ones complement of the register, LSB first as the receiver shifts it)."""
    crc = 0xFFFF
    for b in bits:
        x = (int(b) ^ crc) & 1
        crc >>= 1
        if x:
            crc ^= _CRC_POLY
    crc ^= 0xFFFF
    fcs = np.array([(crc >> i) & 1 for i in range(16)], dtype=np.uint8)
    return np.concatenate([bits, fcs])


# --------------------------------------------------------------------------- RM(30,14) for AACH

_G = np.array([[int(c) for c in row] for row in G_ROWS], dtype=np.uint8)
_INFO = ((np.arange(1 << 14)[:, None] >> np.arange(13, -1, -1)[None, :]) & 1).astype(np.uint8)
_CODEWORDS = (_INFO @ _G) & 1
_CW_INT = (_CODEWORDS.astype(np.uint32) << np.arange(29, -1, -1, dtype=np.uint32)[None, :]).sum(axis=1).astype(np.uint32)
_POP16 = np.array([bin(i).count("1") for i in range(1 << 16)], dtype=np.uint8)


def rm3014_encode(info: np.ndarray) -> np.ndarray:
    return (info.astype(np.uint8) @ _G) & 1


def rm3014_decode(bits: np.ndarray, max_errors: int = 3) -> tuple[np.ndarray, bool]:
    """Nearest-codeword decode of 30 bits -> 14 info bits; ok if within max_errors."""
    rx = int((bits.astype(np.uint32) << np.arange(29, -1, -1, dtype=np.uint32)).sum())
    if lib := native.get("tetra"):
        d = np.empty(1, dtype=np.int32)
        best = lib.tetra_nearest(_CW_INT.ctypes.data, len(_CW_INT), rx, d.ctypes.data)
        return _INFO[best].copy(), int(d[0]) <= max_errors
    x = _CW_INT ^ np.uint32(rx)
    dist = _POP16[x & 0xFFFF] + _POP16[x >> 16]
    best = int(dist.argmin())
    return _INFO[best].copy(), int(dist[best]) <= max_errors


# --------------------------------------------------------------------------- logical channel helpers

def decode_punctured(type5: np.ndarray, scr_init: int, a: int, tail_adjusted_type1_len: int) -> tuple[np.ndarray, bool, float]:
    """descramble -> deinterleave(a) -> depuncture 2/3 -> Viterbi -> CRC.

    `type5` holds K5 bits; the type-1 payload has `tail_adjusted_type1_len` bits (without CRC/tail).
    Returns (type-1 bits, crc_ok, ber%).
    """
    if lib := native.get("tetra"):
        n = len(type5)
        x, body, d = np.ascontiguousarray(type5, dtype=np.uint8), np.empty(tail_adjusted_type1_len + 16, dtype=np.uint8), np.empty(1, dtype=np.int32)
        ok = lib.tetra_decode(x.ctypes.data, n, scr_init & 0xFFFFFFFF, a, _OUT.ctypes.data, len(body), body.ctypes.data, d.ctypes.data)
        if ok >= 0:                     # of the 8/3 n bits of the mother code all but n are erased, see viterbi_decode
            return body[:tail_adjusted_type1_len], bool(ok), max(0, int(d[0]) - (n * 8 // 3 - n)) / n * 100.0
    t4 = scramble(type5, scr_init)
    t3 = deinterleave(t4, a)
    soft = depuncture_2_3(t3)
    dec, ber = viterbi_decode(soft)
    body = dec[: tail_adjusted_type1_len + 16]  # drop 4 tail bits
    return body[:tail_adjusted_type1_len], crc16_ok(body), ber


def encode_punctured(type1: np.ndarray, scr_init: int, a: int, k5: int) -> np.ndarray:
    """Inverse of decode_punctured: CRC, tail, RCPC 2/3, interleave, scramble."""
    t2 = np.concatenate([crc16_append(type1), np.zeros(4, dtype=np.uint8)])
    mother = conv_encode(t2)
    t3 = puncture_2_3(mother, k5)
    t4 = interleave(t3, a)
    return scramble(t4, scr_init)


# Logical channel geometry: (type5 length, interleaver a, type-1 length)
SCH_S = (120, 11, 60)    # BSCH / SCH/S
SCH_H = (216, 101, 124)  # SCH/HD, BNCH, STCH ... (half slot)
SCH_F = (432, 103, 268)  # SCH/F (full slot, BKN1+BKN2)
