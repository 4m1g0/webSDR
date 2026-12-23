"""Reed-Solomon (255,223) over GF(256), CCSDS parameters, interleave depth 4.

Field polynomial x^8+x^7+x^2+x+1 (0x187); generator roots beta^(112+i), i = 0..31 with beta = alpha^11
(CCSDS 131.0-B section 4).  Codeword byte 0 is the highest-order coefficient; the 32 parity bytes come last.

Representation: Meteor-M LRPT frames are decoded in the *conventional* (polynomial) basis, exactly like
artlav's ``meteor_decoder`` (ecc.pas, GPL-3.0), which works on real Meteor signals.  The CCSDS dual-basis
(Berlekamp) conversion tables are therefore not applied.

Implementation written from the CCSDS definition: batched log-table syndromes (numpy), Berlekamp-Massey,
Chien search and Forney in plain Python for the (rare) codewords with errors.
"""
from __future__ import annotations

import numpy as np

PRIM_POLY = 0x187
FCR = 112
BETA_EXP = 11  # beta = alpha^11
NROOTS = 32
N = 255
K = 223

EXP = [0] * 512
LOG = [0] * 256
_x = 1
for _i in range(255):
    EXP[_i] = _x
    LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= PRIM_POLY
for _i in range(255, 512):
    EXP[_i] = EXP[_i - 255]
EXP_A = np.array(EXP, dtype=np.int64)
LOG_A = np.array(LOG, dtype=np.int64)


def gf_mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else EXP[LOG[a] + LOG[b]]


def gf_div(a: int, b: int) -> int:
    if a == 0:
        return 0
    return EXP[(LOG[a] - LOG[b]) % 255]


def _gen_poly():
    g = [1]
    for i in range(NROOTS):
        root = EXP[(BETA_EXP * (FCR + i)) % 255]
        ng = [0] * (len(g) + 1)
        for j, c in enumerate(g):  # g(x) * (x + root), highest degree first
            ng[j] ^= c
            ng[j + 1] ^= gf_mul(c, root)
        g = ng
    return g  # degree 32, g[0] = 1


GEN = _gen_poly()
_GEN_LOG = np.array([LOG[c] if c else -1 for c in GEN[1:]], dtype=np.int64)
_GEN_NZ = np.array([c != 0 for c in GEN[1:]])

# syndrome matrix: exponent of beta^((FCR+i)*(254-j)) as alpha power
_J = np.arange(N)
_SYN_EXP = (BETA_EXP * (FCR + np.arange(NROOTS))[:, None] * (254 - _J)[None, :]) % 255  # (32, 255)


def encode_batch(data: np.ndarray) -> np.ndarray:
    """data: (M, 223) uint8 -> (M, 255) uint8 codewords (systematic, parity appended)."""
    data = np.asarray(data, dtype=np.int64)
    M = data.shape[0]
    reg = np.zeros((M, NROOTS), dtype=np.int64)
    for j in range(K):
        fb = data[:, j] ^ reg[:, 0]
        reg = np.concatenate([reg[:, 1:], np.zeros((M, 1), dtype=np.int64)], axis=1)
        nz = fb != 0
        if nz.any():
            prod = EXP_A[(LOG_A[fb][:, None] + np.where(_GEN_NZ, _GEN_LOG, 0)[None, :])]
            prod = np.where(_GEN_NZ[None, :] & nz[:, None], prod, 0)
            reg ^= prod
    return np.concatenate([data, reg], axis=1).astype(np.uint8)


def syndromes(cw: np.ndarray) -> np.ndarray:
    """cw: (M, 255) -> (M, 32) syndromes S_i = c(beta^(FCR+i))."""
    cw = np.asarray(cw, dtype=np.int64)
    lg = LOG_A[cw]  # (M, 255)
    terms = EXP_A[(lg[:, None, :] + _SYN_EXP[None, :, :])]  # (M, 32, 255)
    terms = np.where((cw != 0)[:, None, :], terms, 0)
    return np.bitwise_xor.reduce(terms, axis=2)


def _poly_eval(poly, x):  # poly[i] coefficient of x^i
    r = 0
    for c in reversed(poly):
        r = gf_mul(r, x) ^ c
    return r


def decode_one(cw: np.ndarray, syn=None):
    """Correct one 255-byte codeword.  Returns (corrected_bytes or None, n_errors); -1 errors = uncorrectable."""
    cw = np.asarray(cw, dtype=np.uint8)
    if syn is None:
        syn = syndromes(cw[None, :])[0]
    S = [int(v) for v in syn]
    if not any(S):
        return cw.copy(), 0
    # Berlekamp-Massey
    lam = [1] + [0] * NROOTS
    b = [1] + [0] * NROOTS
    L = 0
    m = 1
    bb = 1
    for n in range(NROOTS):
        d = S[n]
        for i in range(1, L + 1):
            d ^= gf_mul(lam[i], S[n - i])
        if d == 0:
            m += 1
        elif 2 * L <= n:
            t = lam[:]
            coef = gf_div(d, bb)
            for i in range(NROOTS + 1 - m):
                lam[i + m] ^= gf_mul(coef, b[i])
            L = n + 1 - L
            b = t
            bb = d
            m = 1
        else:
            coef = gf_div(d, bb)
            for i in range(NROOTS + 1 - m):
                lam[i + m] ^= gf_mul(coef, b[i])
            m += 1
    deg = max(i for i, c in enumerate(lam) if c)
    if deg != L or L == 0 or L > NROOTS // 2:
        return None, -1
    # Chien: error locator X = beta^loc, loc = 254 - j ; root of lam at X^-1
    locs = []
    for j in range(N):
        loc = 254 - j
        xinv = EXP[(-BETA_EXP * loc) % 255]
        if _poly_eval(lam, xinv) == 0:
            locs.append(j)
    if len(locs) != L:
        return None, -1
    # Omega = S(x) * lam(x) mod x^32
    omega = [0] * NROOTS
    for i in range(NROOTS):
        v = 0
        for j in range(min(i, L) + 1):
            v ^= gf_mul(lam[j], S[i - j])
        omega[i] = v
    out = cw.copy()
    for j in locs:
        loc = 254 - j
        X = EXP[(BETA_EXP * loc) % 255]
        xinv = EXP[(-BETA_EXP * loc) % 255]
        num = _poly_eval(omega, xinv)
        # lam'(x): odd-degree terms
        dl = 0
        for i in range(1, L + 1, 2):
            dl ^= gf_mul(lam[i], EXP[(LOG[xinv] * (i - 1)) % 255] if xinv else 0)
        if dl == 0:
            return None, -1
        # e = X^(1-FCR) * omega(X^-1) / lam'(X^-1)
        xp = EXP[(BETA_EXP * loc * (1 - FCR)) % 255]
        e = gf_mul(xp, gf_div(num, dl))
        out[j] ^= e
    if np.any(syndromes(out[None, :].astype(np.int64))[0]):
        return None, -1
    return out, L


def decode_frame(data: np.ndarray, interleave: int = 4):
    """Decode ``255*interleave`` interleaved bytes (codeword c = bytes c, c+I, c+2I, ...).

    Returns (corrected bytes (uint8, same layout), per-codeword results list: n_errors or -1)."""
    d = np.asarray(data, dtype=np.uint8)
    cws = d.reshape(N, interleave).T.copy()  # (I, 255)
    syn = syndromes(cws)
    res = []
    out = cws.copy()
    for c in range(interleave):
        if not syn[c].any():
            res.append(0)
            continue
        fixed, n = decode_one(cws[c], syn[c])
        if fixed is None:
            res.append(-1)
        else:
            out[c] = fixed
            res.append(n)
    return out.T.reshape(-1).copy(), res


def encode_frame(data: np.ndarray, interleave: int = 4) -> np.ndarray:
    """``223*interleave`` info bytes -> ``255*interleave`` interleaved bytes."""
    d = np.asarray(data, dtype=np.uint8).reshape(K, interleave).T  # (I, 223)
    cw = encode_batch(d)  # (I, 255)
    return cw.T.reshape(-1).copy()
