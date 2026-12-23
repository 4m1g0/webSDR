"""DMR channel coding (ETSI TS 102 361-1 annex B): encoders and decoders on numpy arrays of bits (uint8 0/1, first bit first).

The generator matrices, the BPTC / trellis interleavers and the CRC masks are those of the standard.  They were typed in from, or
checked against, MMDVMHost (Jonathan Naylor G4KLX, Ian Wraith: BPTC19696.cpp, DMREmbeddedData.cpp, DMRShortLC.cpp, RS129.cpp,
DMRDefines.h, GPL-2.0-or-later; DMRTrellis.cpp, GPL-2.0-only) and dsd-fme (dmr_const.h, ISC; fec.c, GPL-3.0; dmr_bs.c, dmr_34.c, no
licence stated in the file).  Only those constants of the standard were taken, the code itself is new.  docs/dmr.md lists what was
confirmed and how.
"""
from __future__ import annotations

from itertools import combinations

import numpy as np

U8 = np.uint8


def bits(data: bytes) -> np.ndarray:
    return np.unpackbits(np.frombuffer(bytes(data), U8))


def to_bytes(b) -> bytes:
    return np.packbits(np.asarray(b, U8)).tobytes()


def to_int(b) -> int:
    v = 0
    for x in np.asarray(b).tolist():
        v = v << 1 | x
    return v


def from_int(v: int, n: int) -> np.ndarray:
    return np.array([v >> (n - 1 - i) & 1 for i in range(n)], U8)


# ------------------------------------------------------------------ systematic block codes

class BlockCode:
    """Systematic (n, k) code from the parity part of its generator matrix; corrects up to ``t`` errors by syndrome."""

    def __init__(self, parity: list[int], r: int, t: int) -> None:
        self.k, self.r, self.t = len(parity), r, t
        self.n = self.k + r
        self.P = np.array([[p >> (r - 1 - j) & 1 for j in range(r)] for p in parity], U8)
        self._w = 1 << np.arange(r - 1, -1, -1)
        col = parity + [1 << (r - 1 - j) for j in range(r)]          # syndrome of a single error in each position
        self._fix = np.zeros((1 << r, self.n), U8)
        self._err = np.full(1 << r, -1, np.int16)                    # number of errors of each syndrome, -1 = not correctable
        self._err[0] = 0
        for w in range(1, t + 1):
            for pos in combinations(range(self.n), w):
                s = 0
                for p in pos:
                    s ^= col[p]
                if self._err[s] < 0:
                    self._err[s] = w
                    self._fix[s, list(pos)] = 1

    def encode(self, u) -> np.ndarray:
        """``(..., k)`` bits -> ``(..., n)`` bits."""
        u = np.asarray(u, U8)
        return np.concatenate((u, (u @ self.P) & 1), axis=-1)

    def decode(self, c) -> tuple[np.ndarray, np.ndarray]:
        """``(..., n)`` bits -> (corrected bits, number of errors or -1 where they cannot be corrected)."""
        c = np.asarray(c, U8)
        s = (((c[..., :self.k] @ self.P) & 1) ^ c[..., self.k:]) @ self._w
        return c ^ self._fix[s], self._err[s]


HAMMING_7_4 = BlockCode([0b101, 0b111, 0b110, 0b011], 3, 1)
HAMMING_13_9 = BlockCode([0b1111, 0b1110, 0b0111, 0b1010, 0b0101, 0b1011, 0b1100, 0b0110, 0b0011], 4, 1)
HAMMING_15_11 = BlockCode([0b1001, 0b1101, 0b1111, 0b1110, 0b0111, 0b1010, 0b0101, 0b1011, 0b1100, 0b0110, 0b0011], 4, 1)
HAMMING_16_11 = BlockCode([0b10011, 0b11010, 0b11111, 0b11100, 0b01110, 0b10101, 0b01011, 0b10110, 0b11001, 0b01101, 0b00111], 5, 1)
HAMMING_17_12 = BlockCode([0b11011, 0b11111, 0b11101, 0b11100, 0b01110, 0b00111, 0b10001, 0b11010, 0b01101, 0b10100, 0b01010, 0b00101], 5, 1)
GOLAY_20_8 = BlockCode([0b001111011010, 0b110110011001, 0b011011001101, 0b001101100111, 0b110111000110, 0b101010010111,
                        0b100100111110, 0b100011101011], 12, 3)
QR_16_7 = BlockCode([0b001001111, 0b100011110, 0b110110111, 0b111100010, 0b111001001, 0b011100101, 0b001110011], 9, 2)
GOLAY_23_12 = BlockCode([0b11000111010, 0b01100011101, 0b11110110100, 0b01111011010, 0b00111101101, 0b11011001100, 0b01101100110,
                         0b00110110011, 0b11011100011, 0b10101001011, 0b10010011111, 0b10001110101], 11, 3)


# ------------------------------------------------------------------ BPTC (196,96): LC headers, CSBK, data headers, rate 1/2 data

_BPTC_IL = np.arange(196) * 181 % 196                                 # deinterleaved[i] = received[_BPTC_IL[i]]
_BPTC_INFO = np.array([3 + i for i in range(8)] + [15 * r + c for r in range(1, 9) for c in range(11)])      # in the 13 x 15 matrix


def bptc_encode(info) -> np.ndarray:
    m = np.zeros(195, U8)
    m[_BPTC_INFO] = info
    m = m.reshape(13, 15)
    m[:9] = HAMMING_15_11.encode(m[:9, :11])
    m = HAMMING_13_9.encode(m[:9].T).T
    out = np.zeros(196, U8)
    out[_BPTC_IL] = np.concatenate(([0], m.ravel()))
    return out


def bptc_decode(rx) -> tuple[np.ndarray, int, bool]:
    """196 bits -> (96 bits, corrected bits, True when the result is a code word)."""
    rx0 = np.asarray(rx, U8)[_BPTC_IL][1:].reshape(13, 15)
    m = rx0
    for _ in range(6):
        a, er = HAMMING_15_11.decode(m)
        b, ec = HAMMING_13_9.decode(a.T)
        m = b.T
        if not er.any() and not ec.any():
            break
    ok = not (HAMMING_15_11.decode(m)[1].any() or HAMMING_13_9.decode(m.T)[1].any())
    return m.ravel()[_BPTC_INFO], int(np.count_nonzero(m != rx0)), ok


# ------------------------------------------------------------------ variable BPTC: embedded LC (128,77) and short LC (68,36)

_EMB_CS = [(2 + i, 10) for i in range(5)]                             # the 5 checksum bits, most significant first
_EMB_INFO = np.array([16 * r + c for r in range(7) for c in range(11 if r < 2 else 10)])


def checksum5(lc: bytes) -> int:
    return sum(lc[:9]) % 31


def emb_lc_encode(lc: bytes) -> np.ndarray:
    """9 bytes of LC -> the 128 bits spread over the bursts B, C, D and E (32 each)."""
    m = np.zeros(128, U8)
    m[_EMB_INFO] = bits(lc[:9])
    m = m.reshape(8, 16)
    for (r, c), v in zip(_EMB_CS, from_int(checksum5(lc), 5)):
        m[r, c] = v
    m[:7] = HAMMING_16_11.encode(m[:7, :11])
    m[7] = m[:7].sum(axis=0) & 1
    return m.T.ravel()


def emb_lc_decode(rx) -> tuple[bytes | None, int]:
    """128 bits -> (9 bytes of LC or None, corrected bits).  One row with more errors than Hamming corrects is rebuilt from the
    column parity."""
    m0 = np.asarray(rx, U8).reshape(16, 8).T
    m, err = HAMMING_16_11.decode(m0[:7])
    m = np.vstack((m, m0[7]))
    bad = np.flatnonzero(err < 0)
    if len(bad) == 1:
        r = int(bad[0])
        m[r] = 0
        m[r] = m.sum(axis=0) & 1
        if HAMMING_16_11.decode(m[r])[1] != 0:
            return None, 0
    elif len(bad):
        return None, 0
    par = m.sum(axis=0) & 1
    if par.sum() > 1:                                                 # a single bad parity bit is an error of the parity row itself
        return None, 0
    lc = to_bytes(m.ravel()[_EMB_INFO])
    if to_int([m[r, c] for r, c in _EMB_CS]) != checksum5(lc):
        return None, 0
    return lc, int(np.count_nonzero(m[:7] != m0[:7])) + int(par.sum())


_SLC_IL = np.append(np.arange(67) * 4 % 67, 67)


def crc8(b) -> int:
    """x^8 + x^2 + x + 1 over bits (short LC; address hashes)."""
    v = 0
    for x in np.asarray(b).tolist():
        v = (v << 1 & 0xFF) ^ (0x07 if (v >> 7) ^ x else 0)
    return v


def short_lc_encode(info28) -> np.ndarray:
    """28 bits -> the 68 bits carried by four CACH bursts (17 each)."""
    d = np.concatenate((np.asarray(info28, U8), from_int(crc8(info28), 8))).reshape(3, 12)
    m = HAMMING_17_12.encode(d)
    out = np.zeros(68, U8)
    out[_SLC_IL] = np.concatenate((m.ravel(), m.sum(axis=0) & 1))
    return out


def short_lc_decode(rx) -> np.ndarray | None:
    m = np.asarray(rx, U8)[_SLC_IL].reshape(4, 17)
    d, err = HAMMING_17_12.decode(m[:3])
    if (err < 0).any() or ((d.sum(axis=0) + m[3]) & 1).sum() > 1:
        return None
    b = d[:, :12].ravel()
    return b[:28] if to_int(b[28:]) == crc8(b[:28]) else None


# ------------------------------------------------------------------ CACH: TACT (7 bits) + 17 bits of short LC

_TACT_POS = np.array([0, 4, 8, 12, 14, 18, 22])
_CACH_PAY = np.setdiff1d(np.arange(24), _TACT_POS)


def cach_encode(at: int, tc: int, lcss: int, payload) -> np.ndarray:
    out = np.zeros(24, U8)
    out[_TACT_POS] = HAMMING_7_4.encode([at, tc, lcss >> 1, lcss & 1])
    out[_CACH_PAY] = payload
    return out


def cach_decode(b) -> tuple[int, int, int, np.ndarray, int]:
    """24 bits -> (access type, channel 0/1, LCSS, 17 payload bits, TACT errors 0/1)."""
    b = np.asarray(b, U8)
    t, err = HAMMING_7_4.decode(b[_TACT_POS])
    return int(t[0]), int(t[1]), int(t[2]) << 1 | int(t[3]), b[_CACH_PAY], int(err)


# ------------------------------------------------------------------ rate 3/4 trellis

_TREL_IL = np.array([b + 8 * i + j for b, n in ((0, 13), (2, 12), (4, 12), (6, 12)) for i in range(n) for j in (0, 1)])
_TREL_NEXT = np.array([                                               # constellation point for (state, tribit); state = last tribit
    [0, 8, 4, 12, 2, 10, 6, 14], [4, 12, 2, 10, 6, 14, 0, 8], [1, 9, 5, 13, 3, 11, 7, 15], [5, 13, 3, 11, 7, 15, 1, 9],
    [3, 11, 7, 15, 1, 9, 5, 13], [7, 15, 1, 9, 5, 13, 3, 11], [2, 10, 6, 14, 0, 8, 4, 12], [6, 14, 0, 8, 4, 12, 2, 10]])
_TREL_POINT = np.array([[1, -1], [-1, -1], [3, -3], [-3, -3], [-3, -1], [3, -1], [-1, -3], [1, -3],
                        [-3, 3], [3, 3], [-1, 1], [1, 1], [1, 3], [-1, 3], [3, 1], [-3, 1]], np.float32)
DIBIT_SYM = np.array([1, 3, -1, -3])                                  # dibit value -> symbol


def trellis_encode(info) -> np.ndarray:
    """144 bits -> 98 symbols (+-1, +-3)."""
    t = np.append(np.asarray(info, U8).reshape(48, 3) @ [4, 2, 1], 0)
    d = _TREL_POINT[_TREL_NEXT[np.append(0, t[:-1]), t]].ravel()
    return d[_TREL_IL].astype(np.int8)


def trellis_decode(sym) -> tuple[np.ndarray, float]:
    """98 soft symbols -> (144 bits, mean squared distance to the chosen path); Viterbi with a known start and end state."""
    d = np.zeros(98, np.float32)
    d[_TREL_IL] = sym
    d = d.reshape(49, 2)
    bm = ((d[:, None] - _TREL_POINT[None]) ** 2).sum(axis=2)[:, _TREL_NEXT]      # step x state x tribit
    m = np.full(8, 1e9, np.float32)
    m[0] = 0
    back = np.empty((49, 8), np.int64)
    for i in range(49):
        c = m[:, None] + bm[i]
        back[i] = c.argmin(axis=0)
        m = c.min(axis=0)
    out = np.zeros(49, np.int64)
    s = 0                                                              # the last tribit is the flushing zero
    for i in range(48, -1, -1):
        out[i] = s
        s = back[i, s]
    return (out[:48, None] >> np.array([2, 1, 0]) & 1).astype(U8).ravel(), float(m[0]) / 98


# ------------------------------------------------------------------ RS (12,9) over GF(256), 0x11D, roots a, a^2, a^3

_EXP = [1]
for _ in range(254):
    _EXP.append(_EXP[-1] << 1 ^ (0x11D if _EXP[-1] & 0x80 else 0))
_LOG = {v: i for i, v in enumerate(_EXP)}
_EXP += _EXP


def _mul(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


_RS_GEN = (14, 56, 64)                                                 # g(x) = x^3 + 14 x^2 + 56 x + 64 = (x+a)(x+a^2)(x+a^3)


def rs129_parity(msg: bytes) -> bytes:
    r = [0, 0, 0]
    for b in msg[:9]:
        f = b ^ r[0]
        r = [r[1] ^ _mul(f, _RS_GEN[0]), r[2] ^ _mul(f, _RS_GEN[1]), _mul(f, _RS_GEN[2])]
    return bytes(r)


def rs129_decode(cw: bytes) -> tuple[bytes | None, int]:
    """12 bytes -> (9 bytes or None, corrected bytes); corrects one wrong byte."""
    s = [0, 0, 0]
    for i in range(3):
        for b in cw:
            s[i] = _mul(s[i], _EXP[i + 1]) ^ b
    if not any(s):
        return cw[:9], 0
    if all(s) and _mul(s[1], s[1]) == _mul(s[0], s[2]):
        x = (_LOG[s[1]] - _LOG[s[0]]) % 255                            # position from the end
        if x < 12:
            out = bytearray(cw)
            out[11 - x] ^= _EXP[(_LOG[s[0]] - x) % 255]
            return bytes(out[:9]), 1
    return None, 0


# ------------------------------------------------------------------ CRCs and their masks

MASK_LC_HEADER, MASK_LC_TERM = b"\x96\x96\x96", b"\x99\x99\x99"
MASK_PI, MASK_CSBK, MASK_MBC, MASK_DATA, MASK_USBD = 0x6969, 0xA5A5, 0xAAAA, 0xCCCC, 0x3333
MASK9_R12, MASK9_R34, MASK9_R1 = 0x0F0, 0x1FF, 0x10F


def _table(poly: int, n: int) -> list[int]:
    out = []
    for b in range(256):
        v = b << (n - 8)
        for _ in range(8):
            v = v << 1 ^ (poly if v >> (n - 1) & 1 else 0)
        out.append(v & ((1 << n) - 1))
    return out


_T16, _T32 = _table(0x1021, 16), _table(0x04C11DB7, 32)


def crc16(data: bytes, mask: int = 0) -> int:
    """CRC-CCITT (start value 0, inverted) with the data type mask applied."""
    v = 0
    for b in data:
        v = (v << 8 & 0xFFFF) ^ _T16[v >> 8 ^ b]
    return v ^ 0xFFFF ^ mask


def crc9(data: bytes, dbsn: int, mask: int) -> int:
    """CRC-9 of a confirmed data block (its user data, then the 7 bits of its serial number)."""
    v = 0
    for x in bits(data).tolist() + from_int(dbsn, 7).tolist():
        v = (v << 1 & 0x1FF) ^ (0x059 if (v >> 8) ^ x else 0)
    return v ^ 0x1FF ^ mask


def crc32(data: bytes) -> bytes:
    """The 4 bytes that end a packet of (even length) ``data``: the bytes are taken in swapped pairs and the CRC is sent low byte first."""
    v = 0
    for i in range(0, len(data), 2):
        for b in data[i:i + 2][::-1]:
            v = (v << 8 & 0xFFFFFFFF) ^ _T32[v >> 24 ^ b]
    return v.to_bytes(4, "little")
