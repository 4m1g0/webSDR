"""Pure-Python AES (128/192/256), CMAC (RFC 4493) and CTR helpers. No third-party dependency, no aiohttp import.

Written from FIPS-197 and RFC 4493/NIST SP 800-38A. Not constant-time and not meant for protecting secrets:
it exists to verify and decrypt captured LoRaWAN / Meshtastic frames (a few dozen bytes each).
Tests: tests/test_lora_crypto.py (FIPS-197 appendix C vectors, RFC 4493 section 4 vectors).
"""
from __future__ import annotations


def _build_sbox():
    # multiplicative inverse in GF(2^8) + affine transform
    sbox = [0] * 256
    p = q = 1
    while True:
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)          # p *= 3
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ ((q << 1) | (q >> 7)) & 0xFF ^ ((q << 2) | (q >> 6)) & 0xFF ^ ((q << 3) | (q >> 5)) & 0xFF \
            ^ ((q << 4) | (q >> 4)) & 0xFF
        sbox[p] = (x ^ 0x63) & 0xFF
        if p == 1:
            break
    sbox[0] = 0x63
    return bytes(sbox)


SBOX = _build_sbox()
INV_SBOX = bytes(sorted(range(256), key=lambda i: SBOX[i]))


def _xtime(a: int) -> int:
    return ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else a << 1


def _mul(a: int, b: int) -> int:
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r


_M2 = bytes(_mul(i, 2) for i in range(256))
_M3 = bytes(_mul(i, 3) for i in range(256))
_M9 = bytes(_mul(i, 9) for i in range(256))
_M11 = bytes(_mul(i, 11) for i in range(256))
_M13 = bytes(_mul(i, 13) for i in range(256))
_M14 = bytes(_mul(i, 14) for i in range(256))


class AES:
    """AES block cipher with a 16, 24 or 32 byte key."""

    def __init__(self, key: bytes) -> None:
        key = bytes(key)
        if len(key) not in (16, 24, 32):
            raise ValueError("AES key must be 16, 24 or 32 bytes")
        self.nr = len(key) // 4 + 6
        self.rk = self._expand(key)

    def _expand(self, key: bytes):
        nk = len(key) // 4
        w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
        rcon = 1
        for i in range(nk, 4 * (self.nr + 1)):
            t = list(w[i - 1])
            if i % nk == 0:
                t = t[1:] + t[:1]
                t = [SBOX[b] for b in t]
                t[0] ^= rcon
                rcon = _xtime(rcon)
            elif nk > 6 and i % nk == 4:
                t = [SBOX[b] for b in t]
            w.append([a ^ b for a, b in zip(w[i - nk], t)])
        return [bytes(sum((w[4 * r + c] for c in range(4)), [])) for r in range(self.nr + 1)]

    def encrypt_block(self, blk: bytes) -> bytes:
        if len(blk) != 16:
            raise ValueError("block must be 16 bytes")
        s = [a ^ b for a, b in zip(blk, self.rk[0])]
        for r in range(1, self.nr + 1):
            s = [SBOX[b] for b in s]
            # ShiftRows (state is column-major: s[4*c + r])
            s = [s[(4 * (c + r) + r) % 16] for c in range(4) for r in range(4)]
            if r != self.nr:
                t = []
                for c in range(4):
                    a0, a1, a2, a3 = s[4 * c:4 * c + 4]
                    t += [_M2[a0] ^ _M3[a1] ^ a2 ^ a3, a0 ^ _M2[a1] ^ _M3[a2] ^ a3,
                          a0 ^ a1 ^ _M2[a2] ^ _M3[a3], _M3[a0] ^ a1 ^ a2 ^ _M2[a3]]
                s = t
            s = [a ^ b for a, b in zip(s, self.rk[r])]
        return bytes(s)

    def decrypt_block(self, blk: bytes) -> bytes:
        if len(blk) != 16:
            raise ValueError("block must be 16 bytes")
        s = [a ^ b for a, b in zip(blk, self.rk[self.nr])]
        for r in range(self.nr - 1, -1, -1):
            # InvShiftRows
            s = [s[(4 * (c - r) + r) % 16] for c in range(4) for r in range(4)]
            s = [INV_SBOX[b] for b in s]
            s = [a ^ b for a, b in zip(s, self.rk[r])]
            if r != 0:
                t = []
                for c in range(4):
                    a0, a1, a2, a3 = s[4 * c:4 * c + 4]
                    t += [_M14[a0] ^ _M11[a1] ^ _M13[a2] ^ _M9[a3], _M9[a0] ^ _M14[a1] ^ _M11[a2] ^ _M13[a3],
                          _M13[a0] ^ _M9[a1] ^ _M14[a2] ^ _M11[a3], _M11[a0] ^ _M13[a1] ^ _M9[a2] ^ _M14[a3]]
                s = t
        return bytes(s)


def aes_encrypt(key: bytes, block: bytes) -> bytes:
    return AES(key).encrypt_block(block)


def aes_decrypt(key: bytes, block: bytes) -> bytes:
    return AES(key).decrypt_block(block)


def aes_ecb(key: bytes, data: bytes, decrypt: bool = False) -> bytes:
    if len(data) % 16:
        raise ValueError("data length must be a multiple of 16")
    a = AES(key)
    f = a.decrypt_block if decrypt else a.encrypt_block
    return b"".join(f(data[i:i + 16]) for i in range(0, len(data), 16))


def _lshift(b: bytes) -> bytes:
    v = (int.from_bytes(b, "big") << 1) & ((1 << 128) - 1)
    return v.to_bytes(16, "big")


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def aes_cmac(key: bytes, msg: bytes) -> bytes:
    """AES-CMAC (RFC 4493), 16-byte tag."""
    a = AES(key)
    L = a.encrypt_block(bytes(16))
    k1 = _lshift(L)
    if L[0] & 0x80:
        k1 = k1[:15] + bytes([k1[15] ^ 0x87])
    k2 = _lshift(k1)
    if k1[0] & 0x80:
        k2 = k2[:15] + bytes([k2[15] ^ 0x87])
    n = (len(msg) + 15) // 16
    if n == 0:
        n, complete = 1, False
    else:
        complete = len(msg) % 16 == 0
    last = msg[16 * (n - 1):]
    if complete:
        last = _xor(last, k1)
    else:
        last = _xor(last + b"\x80" + bytes(15 - len(last)), k2)
    x = bytes(16)
    for i in range(n - 1):
        x = a.encrypt_block(_xor(x, msg[16 * i:16 * i + 16]))
    return a.encrypt_block(_xor(x, last))


def aes_ctr(key: bytes, counter_block: bytes, data: bytes) -> bytes:
    """AES-CTR with a 16-byte initial counter block, incremented as a 128-bit big-endian integer."""
    if len(counter_block) != 16:
        raise ValueError("counter block must be 16 bytes")
    a = AES(key)
    ctr = int.from_bytes(counter_block, "big")
    out = bytearray()
    for i in range(0, len(data), 16):
        ks = a.encrypt_block(ctr.to_bytes(16, "big"))
        out += bytes(x ^ y for x, y in zip(data[i:i + 16], ks))
        ctr = (ctr + 1) & ((1 << 128) - 1)
    return bytes(out)
