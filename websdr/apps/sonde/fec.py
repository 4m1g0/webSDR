"""Error correction and checksums of the radiosonde formats: Reed-Solomon (255,231), CRC-16, Hamming (8,4), Meteomodem check.

Constants and conventions follow the rs1729/RS project (GPL-3, ``ecc/`` and ``demod/mod/``); the code is written from scratch
except ``m10_check``, a transcription of ``update_checkM10``.
"""
from __future__ import annotations

import numpy as np

# ---------------------------------------------------------------- GF(256), x^8+x^4+x^3+x^2+1, generator 2

EXP = np.zeros(512, dtype=np.int64)
LOG = np.zeros(256, dtype=np.int64)
_x = 1
for _i in range(255):
    EXP[_i] = EXP[_i + 255] = _x
    LOG[_x] = _i
    _x = (_x << 1) ^ (0x11D if _x & 0x80 else 0)
EXP[510:] = EXP[:2]
_E, _L = EXP.tolist(), LOG.tolist()

RS_N, RS_R = 255, 24
RS_K = RS_N - RS_R


def _mul(a: int, b: int) -> int:
    return _E[_L[a] + _L[b]] if a and b else 0


def _poly_mul(a: list, b: list) -> list:
    out = [0] * (len(a) + len(b) - 1)
    for i, x in enumerate(a):
        if x:
            for j, y in enumerate(b):
                out[i + j] ^= _mul(x, y)
    return out


def _poly_eval(p: list, lx: int) -> int:
    """p (lowest power first) at alpha^lx."""
    v = 0
    for i, c in enumerate(p):
        if c:
            v ^= _E[(_L[c] + lx * i) % 255]
    return v


_GEN = [1]
for _i in range(RS_R):                                         # roots alpha^0 .. alpha^23
    _GEN = _poly_mul(_GEN, [_E[_i], 1])
_SYN = (np.arange(RS_R)[:, None] * np.arange(RS_N)[None, :]) % 255


def rs_encode(msg) -> np.ndarray:
    """231 message bytes -> 255 byte codeword, parity (24 bytes) first; index i is the coefficient of x^i."""
    cw = [0] * RS_R + [int(v) for v in msg]
    rem = list(cw)
    for i in range(RS_N - 1, RS_R - 1, -1):
        c = rem[i]
        if c:
            for j, g in enumerate(_GEN):
                rem[i - RS_R + j] ^= _mul(c, g)
    return np.array(rem[:RS_R] + cw[RS_R:], dtype=np.uint8)


def syndromes(cw: np.ndarray) -> list:
    nz = np.flatnonzero(cw)
    if not len(nz):
        return [0] * RS_R
    return np.bitwise_xor.reduce(EXP[LOG[cw[nz]][None, :] + _SYN[:, nz]], axis=1).tolist()


def rs_decode(cw, erasures=()) -> tuple[np.ndarray, int] | None:
    """Correct a codeword (parity first): ``2 * errors + erasures <= 24``.  Returns (codeword, bytes changed) or None."""
    cw = np.array(cw, dtype=np.uint8)
    s = syndromes(cw)
    if not any(s):
        return cw, 0
    era = [int(e) for e in erasures]
    if len(era) > RS_R:
        return None
    lam = [1]                                                  # erasure locator, then Berlekamp-Massey from there
    for e in era:
        lam = _poly_mul(lam, [1, _E[e]])
    b, ll = list(lam), len(era)
    for r in range(len(era), RS_R):
        d = 0
        for i, c in enumerate(lam):
            if i <= r:
                d ^= _mul(c, s[r - i])
        b = [0] + b
        if d:
            t = lam + [0] * (len(b) - len(lam))
            for i, c in enumerate(b):
                t[i] ^= _mul(d, c)
            if 2 * ll <= r + len(era):
                inv = 255 - _L[d]
                b = [_E[(_L[c] + inv) % 255] if c else 0 for c in lam]
                ll = r + 1 + len(era) - ll
            lam = t
    while len(lam) > 1 and lam[-1] == 0:
        lam.pop()
    deg = len(lam) - 1
    if deg != ll or 2 * deg - len(era) > RS_R:
        return None
    pos = [p for p in range(RS_N) if _poly_eval(lam, -p % 255) == 0]
    if len(pos) != deg:
        return None
    om = _poly_mul(s, lam)[:RS_R]
    dl = [lam[i] if i % 2 else 0 for i in range(1, len(lam))]  # formal derivative
    changed = 0
    for p in pos:
        li = -p % 255
        den = _poly_eval(dl, li)
        if not den:
            return None
        v = _poly_eval(om, li)
        if v:                                                  # Forney with first root alpha^0: e = X * omega(1/X) / lambda'(1/X)
            cw[p] ^= _E[(_L[v] - _L[den] + p) % 255]
            changed += 1
    return None if any(syndromes(cw)) else (cw, changed)


# ---------------------------------------------------------------- checksums

_CRC = []
for _i in range(256):
    _c = _i << 8
    for _ in range(8):
        _c = ((_c << 1) ^ 0x1021 if _c & 0x8000 else _c << 1) & 0xFFFF
    _CRC.append(_c)


def crc16(data, init: int = 0xFFFF) -> int:
    """CRC-16, polynomial 0x1021, most significant bit first, no final xor."""
    c = init
    for b in bytes(data):
        c = ((c << 8) & 0xFFFF) ^ _CRC[(c >> 8) ^ b]
    return c


def m10_check(data) -> int:
    """16-bit check of the Meteomodem M10 / M20 frames."""
    c = 0
    for b in bytes(data):
        b = (b >> 1) | ((b & 1) << 7)
        b ^= b >> 2
        t = (c & 0x3F) | (((c ^ (c >> 2) ^ (c >> 4)) & 1) << 6) | ((((c >> 1) ^ (c >> 3) ^ (c >> 5)) & 1) << 7)
        s = (c >> 7) & 0xFF
        s ^= s >> 2
        c = ((c & 0xFF) << 8) | (b ^ t ^ s)
    return c


# ---------------------------------------------------------------- Hamming (8,4) of the DFM sondes (4 data + 4 parity bits)

_G = np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1], [0, 1, 1, 1], [1, 0, 1, 1], [1, 1, 0, 1], [1, 1, 1, 0]])
_NIB = (np.arange(16)[:, None] >> np.arange(3, -1, -1)) & 1
HAMMING = ((_NIB @ _G.T) % 2).astype(np.uint8)                  # 16 codewords x 8 bits


def hamming_decode(soft: np.ndarray) -> tuple[np.ndarray, int]:
    """Maximum-likelihood decision of soft words (n, 8), positive = 1.  Returns (nibbles, hard bits that had to change)."""
    n = np.argmax(soft @ (2.0 * HAMMING.T - 1.0), axis=1)
    return n, int(np.count_nonzero((soft > 0) != HAMMING[n].astype(bool)))
