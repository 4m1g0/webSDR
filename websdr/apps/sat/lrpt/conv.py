"""CCSDS convolutional code (rate 1/2, K=7) and a batched soft-decision Viterbi decoder in numpy.

Conventions (identical to artlav's ``meteor_decoder`` / ``medet``, GPL-3.0, which decodes real Meteor-M signals):

* shift register ``sh = ((sh << 1) | bit) & 0x7F`` (newest bit in the LSB);
* output 1 (``G1``) = parity(sh & 0x4F), output 2 (``G2``) = parity(sh & 0x6D) (the CCSDS 171/133 octal code written
  with the newest bit in the LSB); neither output is inverted;
* soft symbols: positive value = coded bit 0, negative = coded bit 1.

The decoder is vectorised over *segments*: a long soft stream is cut into overlapping segments (``seg`` trellis
steps of payload plus ``overlap`` steps of warm-up on each side) and all segments are decoded in parallel, so
the Python loop runs over trellis steps only, not over bits of the stream.
"""
from __future__ import annotations

import numpy as np

from websdr import native

K = 7
N_STATES = 64
POLY1 = 0x4F
POLY2 = 0x6D
ASM = 0x1ACFFC1D


def _parity(x: int) -> int:
    return bin(x).count("1") & 1


def encode(bits: np.ndarray) -> np.ndarray:
    """Encode info bits (0/1) from the all-zero state; returns the 2*len(bits) coded bits (G1, G2 interleaved)."""
    b = np.asarray(bits, dtype=np.uint8)
    n = len(b)
    pad = np.concatenate([np.zeros(6, dtype=np.uint8), b])

    def tap(k):  # bit k of the register = input delayed by k
        return pad[6 - k:6 - k + n]

    g1 = tap(0) ^ tap(1) ^ tap(2) ^ tap(3) ^ tap(6)
    g2 = tap(0) ^ tap(2) ^ tap(3) ^ tap(5) ^ tap(6)
    out = np.empty(2 * n, dtype=np.uint8)
    out[0::2] = g1
    out[1::2] = g2
    return out


def bits_from_int(v: int, n: int) -> np.ndarray:
    return np.array([(v >> (n - 1 - i)) & 1 for i in range(n)], dtype=np.uint8)


def asm_soft_pattern() -> np.ndarray:
    """Expected soft values (+1 = bit 0) of the convolutionally encoded ASM, 52 values.

    The first 12 coded bits (6 info bits) depend on the unknown state before the ASM and are dropped, so
    the pattern is independent of the preceding data.  It starts 12 coded bits after the ASM's first coded bit.
    """
    coded = encode(bits_from_int(ASM, 32))
    return (1 - 2 * coded[12:].astype(np.float32))


def nrzm_encode(bits: np.ndarray, last: int = 0) -> np.ndarray:
    """NRZ-M (differential) encode: out[n] = in[n] xor out[n-1] (out[-1] = ``last``)."""
    b = np.asarray(bits, dtype=np.uint8)
    return (np.bitwise_xor.accumulate(b) ^ np.uint8(last)).astype(np.uint8)


def nrzm_decode(bits: np.ndarray, last: int = 0) -> np.ndarray:
    """Inverse of :func:`nrzm_encode`: out[n] = in[n] xor in[n-1] (in[-1] = ``last``)."""
    b = np.asarray(bits, dtype=np.uint8)
    out = np.empty_like(b)
    out[0] = b[0] ^ np.uint8(last)
    out[1:] = b[1:] ^ b[:-1]
    return out


def asm_soft_pattern_nrzm() -> np.ndarray:
    """Like :func:`asm_soft_pattern` for a transmission whose info bits are NRZ-M encoded before the convolutional
    coder (Meteor-M2-3/M2-4 style).  The unknown previous bit only inverts it, so correlate with ``abs()``."""
    coded = encode(nrzm_encode(bits_from_int(ASM, 32)))
    return (1 - 2 * coded[12:].astype(np.float32))


ASM_PATTERN = asm_soft_pattern()
ASM_PATTERN_NRZM = asm_soft_pattern_nrzm()
ASM_PATTERN_OFFSET = 12  # coded bits between the ASM start and the pattern start


# trellis tables ------------------------------------------------------------------------------------------------
def _build_trellis():
    o0 = np.zeros(N_STATES, dtype=np.int64)
    o1 = np.zeros(N_STATES, dtype=np.int64)
    for ns in range(N_STATES):
        b = ns & 1
        for x in (0, 1):
            p = (ns >> 1) | (x << 5)
            sh = (p << 1) | b
            oi = (_parity(sh & POLY1) << 1) | _parity(sh & POLY2)
            (o0 if x == 0 else o1)[ns] = oi
    return o0, o1


_O0, _O1 = _build_trellis()
_P0 = np.arange(N_STATES) >> 1
_E = np.array([[1 - 2 * ((oi >> 1) & 1), 1 - 2 * (oi & 1)] for oi in range(4)], dtype=np.float32)  # expected signs
_SIGNS = np.concatenate([_E[_O0].T, _E[_O1].T]).astype(np.float32, order="C")  # the same by new state, for the C version


def viterbi_batch(soft: np.ndarray) -> np.ndarray:
    """Decode a batch of independent soft streams.  ``soft`` is (B, 2*T) float32; returns (B, T) uint8 info bits.

    Every stream starts with all states equally likely and the best end state is traced back; the caller is
    expected to discard the warm-up/tail overlap.
    """
    soft = np.asarray(soft, dtype=np.float32)
    B, n2 = soft.shape
    T = n2 // 2
    if lib := native.get("lrpt"):
        soft, out = np.ascontiguousarray(soft[:, :2 * T]), np.empty((B, T), dtype=np.uint8)
        if lib.lrpt_viterbi(soft.ctypes.data, B, T, _SIGNS.ctypes.data, out.ctypes.data) == 0:
            return out
    s1 = soft[:, 0:2 * T:2]
    s2 = soft[:, 1:2 * T:2]
    # branch metric (correlation) for the four possible output pairs: (T, B, 4)
    bm = np.empty((T, B, 4), dtype=np.float32)
    for oi in range(4):
        bm[:, :, oi] = (_E[oi, 0] * s1 + _E[oi, 1] * s2).T
    bm0 = np.ascontiguousarray(bm[:, :, _O0]).reshape(T, B, 32, 2)  # branch metric of predecessor q   -> state 2q+b
    bm1 = np.ascontiguousarray(bm[:, :, _O1]).reshape(T, B, 32, 2)  # branch metric of predecessor q+32 -> state 2q+b
    dec = np.empty((T, B, 32, 2), dtype=bool)
    pm = np.zeros((B, N_STATES), dtype=np.float32)
    pn = np.empty((B, N_STATES), dtype=np.float32)
    c0 = np.empty((B, 32, 2), dtype=np.float32)
    c1 = np.empty((B, 32, 2), dtype=np.float32)
    add, gt, mx = np.add, np.greater, np.maximum
    for t in range(T):
        add(pm[:, :32, None], bm0[t], out=c0)
        add(pm[:, 32:, None], bm1[t], out=c1)
        gt(c1, c0, out=dec[t])
        mx(c0, c1, out=pn.reshape(B, 32, 2))
        pm, pn = pn, pm
        if (t & 63) == 63:
            pm -= pm.max(axis=1, keepdims=True)
    dec = dec.reshape(T, B, N_STATES)
    s = pm.argmax(axis=1)
    out = np.empty((T, B), dtype=np.uint8)
    ar = np.arange(B)
    for t in range(T - 1, -1, -1):
        out[t] = s & 1
        s = (s >> 1) | (dec[t][ar, s].astype(np.int64) << 5)
    return out.T


def viterbi_stream(soft: np.ndarray, start: int, n_bits: int, seg: int = 1024, overlap: int = 48,
                   max_batch: int = 64) -> np.ndarray:
    """Decode ``n_bits`` info bits whose first coded bit is ``soft[start]`` (start may be negative / beyond the
    array: missing soft values are treated as erasures, i.e. 0).  Segments are decoded in parallel."""
    soft = np.asarray(soft, dtype=np.float32)
    nseg = -(-n_bits // seg)
    out = np.empty(nseg * seg, dtype=np.uint8)
    seg_idx = np.arange(nseg)
    L = seg + 2 * overlap
    for b0 in range(0, nseg, max_batch):
        ids = seg_idx[b0:b0 + max_batch]
        first = start + 2 * (ids * seg - overlap)  # soft index of each segment's first coded bit
        idx = first[:, None] + np.arange(2 * L)[None, :]
        valid = (idx >= 0) & (idx < len(soft))
        block = np.where(valid, soft[np.clip(idx, 0, max(len(soft) - 1, 0))], 0.0).astype(np.float32)
        bits = viterbi_batch(block)
        out[b0 * seg:(b0 + len(ids)) * seg] = bits[:, overlap:overlap + seg].reshape(-1)
    return out[:n_bits]


def viterbi_frames(soft: np.ndarray, starts, n_bits: int, seg: int = 1024, overlap: int = 48,
                   max_batch: int = 64) -> np.ndarray:
    """Decode several frames (``n_bits`` info bits each, first coded bit at each ``starts[i]``) in one parallel
    batch.  Returns (len(starts), n_bits) uint8."""
    soft = np.asarray(soft, dtype=np.float32)
    starts = np.asarray(starts, dtype=np.int64)
    nseg = -(-n_bits // seg)
    L = seg + 2 * overlap
    first = (starts[:, None] + 2 * (np.arange(nseg)[None, :] * seg - overlap)).reshape(-1)  # (F*nseg,)
    out = np.empty((len(first), seg), dtype=np.uint8)
    for b0 in range(0, len(first), max_batch):
        f = first[b0:b0 + max_batch]
        idx = f[:, None] + np.arange(2 * L)[None, :]
        valid = (idx >= 0) & (idx < len(soft))
        block = np.where(valid, soft[np.clip(idx, 0, max(len(soft) - 1, 0))], 0.0).astype(np.float32)
        out[b0:b0 + len(f)] = viterbi_batch(block)[:, overlap:overlap + seg]
    return out.reshape(len(starts), nseg * seg)[:, :n_bits]
