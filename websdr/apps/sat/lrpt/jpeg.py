"""Meteor-M LRPT image segment codec: JPEG-like 8x8 DCT MCUs with the standard JPEG luminance Huffman tables.

Each image packet carries 14 consecutive MCUs (8x8 pixel blocks) of one scan line stripe.  Per MCU: DC difference
(DC luminance Huffman category + magnitude bits, predicted from the previous MCU of the same packet, reset to 0 at the
packet start) then AC coefficients in zigzag order (standard JPEG AC luminance Huffman table: run/size, EOB = 0x00,
ZRL = 0xF0).  The quantisation table is the standard JPEG luminance table scaled by the packet's quality byte ``q``.

The table values and the scaling rule follow artlav's ``meteor_decoder`` (huffman.pas, met_jpg.pas; GPL-3.0,
Copyright (C) Artyom Litvinovich), which decodes real Meteor-M2 imagery; the code here is a numpy reimplementation.
The Huffman tables are the standard ITU-T T.81 Annex K.3 tables.
"""
from __future__ import annotations

import numpy as np
from scipy.fft import idctn, dctn

from websdr import native

MCU_PER_PACKET = 14

STD_QUANT = np.array([
    16, 11, 10, 16, 24, 40, 51, 61,
    12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77,
    24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101,
    72, 92, 95, 98, 112, 100, 103, 99], dtype=np.float32)

# ZIGZAG_POS[i] = position in the zigzag scan of natural (row-major) index i
ZIGZAG_POS = np.array([
    0, 1, 5, 6, 14, 15, 27, 28,
    2, 4, 7, 13, 16, 26, 29, 42,
    3, 8, 12, 17, 25, 30, 41, 43,
    9, 11, 18, 24, 31, 40, 44, 53,
    10, 19, 23, 32, 39, 45, 52, 54,
    20, 22, 33, 38, 46, 51, 55, 60,
    21, 34, 37, 47, 50, 56, 59, 61,
    35, 36, 48, 49, 57, 58, 62, 63], dtype=np.int64)
# natural index of the k-th zigzag coefficient
ZIGZAG_NAT = np.argsort(ZIGZAG_POS)

# T.81 Annex K.3.3 default luminance AC table: bits[1..16] and the 162 values
_AC_BITS = [0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 125]
_AC_VALS = [
    1, 2, 3, 0, 4, 17, 5, 18, 33, 49, 65, 6, 19, 81, 97, 7, 34, 113, 20, 50, 129, 145, 161, 8, 35, 66, 177, 193,
    21, 82, 209, 240, 36, 51, 98, 114, 130, 9, 10, 22, 23, 24, 25, 26, 37, 38, 39, 40, 41, 42, 52, 53, 54, 55,
    56, 57, 58, 67, 68, 69, 70, 71, 72, 73, 74, 83, 84, 85, 86, 87, 88, 89, 90, 99, 100, 101, 102, 103, 104,
    105, 106, 115, 116, 117, 118, 119, 120, 121, 122, 131, 132, 133, 134, 135, 136, 137, 138, 146, 147,
    148, 149, 150, 151, 152, 153, 154, 162, 163, 164, 165, 166, 167, 168, 169, 170, 178, 179, 180, 181,
    182, 183, 184, 185, 186, 194, 195, 196, 197, 198, 199, 200, 201, 202, 210, 211, 212, 213, 214, 215,
    216, 217, 218, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 241, 242, 243, 244, 245, 246, 247,
    248, 249, 250]
# T.81 K.3.1 DC luminance: categories 0..11
_DC_BITS = [0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0]
_DC_VALS = list(range(12))


def _canonical(bits, vals):
    """JPEG canonical Huffman code assignment -> {symbol: (code, length)}."""
    codes = {}
    code = 0
    k = 0
    for length in range(1, 17):
        for _ in range(bits[length - 1]):
            codes[vals[k]] = (code, length)
            code += 1
            k += 1
        code <<= 1
    return codes


AC_CODES = _canonical(_AC_BITS, _AC_VALS)  # symbol = (run << 4) | size
DC_CODES = _canonical(_DC_BITS, _DC_VALS)  # symbol = category


def _lookup(codes):
    """16-bit peek table -> (symbol, length); symbol -1 = invalid."""
    sym = np.full(65536, -1, dtype=np.int32)
    ln = np.zeros(65536, dtype=np.int32)
    for s, (code, length) in codes.items():
        lo = code << (16 - length)
        hi = (code + 1) << (16 - length)
        sym[lo:hi] = s
        ln[lo:hi] = length
    return sym.tolist(), ln.tolist()


_AC_SYM, _AC_LEN = _lookup(AC_CODES)
_DC_SYM, _DC_LEN = _lookup(DC_CODES)
_TABLES = [np.array(t, dtype=np.int32) for t in (_DC_SYM, _DC_LEN, _AC_SYM, _AC_LEN)]  # for the C version


def quant_table(q: int) -> np.ndarray:
    """Quantisation table (natural order, 64 ints) for quality byte q (meteor_decoder's rule)."""
    f = 5000.0 / q if 20 < q < 50 else 200.0 - 2.0 * q
    t = np.rint(np.float32(f) / np.float32(100.0) * STD_QUANT).astype(np.int64)
    return np.maximum(t, 1)


def _extend(cat: int, v: int) -> int:
    if cat == 0:
        return 0
    return v if (v >> (cat - 1)) else v - ((1 << cat) - 1)


def decode_coefficients(data: bytes, n_mcu: int = MCU_PER_PACKET):
    """Huffman-decode up to ``n_mcu`` MCUs.  Returns (zigzag coefficient array (m, 64) int, bits_used, error flag)."""
    if lib := native.get("lrpt"):
        z, used = np.empty((n_mcu, 64), dtype=np.int64), np.zeros(2, dtype=np.int64)
        raw = np.frombuffer(data, dtype=np.uint8)
        m = lib.lrpt_huffman(raw.ctypes.data, len(raw), n_mcu, *(t.ctypes.data for t in _TABLES), z.ctypes.data, used.ctypes.data)
        return z[:m], int(used[0]), bool(used[1])
    nb = len(data) * 8
    val = int.from_bytes(data, "big")

    def peek16(pos):
        shift = nb - pos - 16
        return ((val >> shift) if shift >= 0 else (val << -shift)) & 0xFFFF

    def fetch(pos, n):
        if n == 0:
            return 0
        shift = nb - pos - n
        return ((val >> shift) if shift >= 0 else (val << -shift)) & ((1 << n) - 1)

    out = []
    pos = 0
    prev_dc = 0
    err = False
    for _ in range(n_mcu):
        if pos >= nb:
            err = True
            break
        w = peek16(pos)
        cat = _DC_SYM[w]
        if cat < 0:
            err = True
            break
        pos += _DC_LEN[w]
        dc = _extend(cat, fetch(pos, cat)) + prev_dc
        pos += cat
        prev_dc = dc
        z = [0] * 64
        z[0] = dc
        k = 1
        bad = False
        while k < 64:
            w = peek16(pos)
            sym = _AC_SYM[w]
            if sym < 0:
                bad = True
                break
            pos += _AC_LEN[w]
            run, size = sym >> 4, sym & 15
            if run == 0 and size == 0:
                break
            k += run
            if size:
                if k > 63:
                    bad = True
                    break
                z[k] = _extend(size, fetch(pos, size))
                pos += size
                k += 1
            elif run == 15:
                k += 1  # ZRL: 16 zeros total (15 counted above + this one)
        if bad:
            err = True
            break
        out.append(z)
    return np.array(out, dtype=np.int64).reshape(-1, 64), pos, err


def coefficients_to_pixels(zz: np.ndarray, q: int) -> np.ndarray:
    """(m, 64) zigzag-ordered quantised coefficients -> (m, 8, 8) uint8 pixels."""
    if len(zz) == 0:
        return np.zeros((0, 8, 8), dtype=np.uint8)
    qt = quant_table(q)
    nat = zz[:, ZIGZAG_POS] * qt[None, :]  # natural order: coefficient i is zz[zigzag_pos[i]]
    blocks = nat.reshape(-1, 8, 8).astype(np.float64)
    pix = idctn(blocks, axes=(1, 2), norm="ortho") + 128.0
    return np.clip(np.rint(pix), 0, 255).astype(np.uint8)


def decode_segment(data: bytes, q: int):
    """Decode the MCU payload of one image packet.  Returns (pixels (m, 8, 8) uint8, error flag), m <= 14."""
    zz, _, err = decode_coefficients(data)
    return coefficients_to_pixels(zz, q), err


# encoder (used by the test-suite and by the synthetic signal generator) ----------------------------------------
def _size_of(v: int) -> int:
    return abs(v).bit_length()


def _mag_bits(v: int, size: int) -> int:
    return v if v >= 0 else v + (1 << size) - 1


def encode_segment(pixels: np.ndarray, q: int) -> bytes:
    """Encode (m<=14, 8, 8) uint8 blocks into the packet MCU payload (zero-padded to whole bytes)."""
    qt = quant_table(q)
    blocks = np.asarray(pixels, dtype=np.float64) - 128.0
    coef = dctn(blocks, axes=(1, 2), norm="ortho").reshape(-1, 64)
    quant = np.rint(coef / qt[None, :]).astype(np.int64)
    zz = quant[:, ZIGZAG_NAT]
    bits = []

    def put(code, length):
        bits.append((code, length))

    prev = 0
    for z in zz:
        diff = int(z[0]) - prev
        prev = int(z[0])
        cat = _size_of(diff)
        put(*DC_CODES[cat])
        if cat:
            put(_mag_bits(diff, cat), cat)
        last = 0
        for k in range(63, 0, -1):
            if z[k]:
                last = k
                break
        run = 0
        for k in range(1, last + 1):
            v = int(z[k])
            if v == 0:
                run += 1
                continue
            while run > 15:
                put(*AC_CODES[0xF0])
                run -= 16
            s = _size_of(v)
            put(*AC_CODES[(run << 4) | s])
            put(_mag_bits(v, s), s)
            run = 0
        if last < 63:
            put(*AC_CODES[0x00])
    acc = 0
    n = 0
    for code, length in bits:
        acc = (acc << length) | code
        n += length
    pad = (-n) % 8
    acc <<= pad
    return acc.to_bytes((n + pad) // 8, "big")
