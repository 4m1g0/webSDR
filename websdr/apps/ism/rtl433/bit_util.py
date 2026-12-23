"""Bit/byte utilities for decoders, ported from rtl_433 src/bit_util.c, include/bit_util.h and the helpers of
src/decoder_util.c.

Ported from rtl_433 (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark.

Conventions (same as C):

* ``message`` is any bytes-like object (``bytes``, ``bytearray``, ``memoryview``, a ``bitbuffer.bb[row]``).
* ``nbytes`` / ``num_bytes`` is the number of bytes of ``message`` to process (``message[:nbytes]``).
* Functions return plain Python ints already masked to the width of the C return type (``uint8_t`` -> 0..255 ...).
* In-place functions (``reflect_bytes``, ``reflect_nibbles``, ``ccitt_whitening``, ``ibm_whitening``) need a mutable
  buffer (``bytearray`` / ``bb[row]``).

Beware of C integer semantics in decoder code (Python ints do not wrap): use ``u8``, ``u16``, ``u32``, ``s8``, ``s16``,
``s32`` and ``f32`` from this module where the C code relies on a ``uint8_t`` / ``int16_t`` / ``float`` conversion.
"""
from __future__ import annotations

import struct
from functools import lru_cache

__all__ = [
    "u8", "u16", "u32", "s8", "s16", "s32", "f32",
    "reverse8", "reverse32", "reflect_bytes", "reflect4", "reflect_nibbles",
    "extract_nibbles_4b1s", "extract_bytes_uart_8n1", "extract_bytes_uart_8n2", "extract_bytes_uart_8o1",
    "extract_bits_symbols",
    "crc4", "crc7", "crc8", "crc8le", "crc16lsb", "crc16", "crc16_ccitt",
    "lfsr_digest8", "lfsr_digest8_reverse", "lfsr_digest8_reflect", "lfsr_digest16",
    "ccitt_whitening", "ibm_whitening",
    "parity8", "parity_bytes", "xor_bytes", "add_bytes", "add_nibbles",
    "bitrow_get_bit", "bitrow_get_byte",
]

from .bitbuffer import bitrow_get_bit, bitrow_get_byte  # noqa: E402  (re-exported, same names as in bitbuffer.h)


# --------------------------------------------------------------------------------------- C integer conversions
def u8(x: int) -> int:
    """C cast to ``uint8_t``."""
    return x & 0xFF


def u16(x: int) -> int:
    """C cast to ``uint16_t``."""
    return x & 0xFFFF


def u32(x: int) -> int:
    """C cast to ``uint32_t``."""
    return x & 0xFFFFFFFF


def s8(x: int) -> int:
    """C cast to ``int8_t`` (sign extension)."""
    x &= 0xFF
    return x - 0x100 if x & 0x80 else x


def s16(x: int) -> int:
    """C cast to ``int16_t`` (sign extension), e.g. ``(int16_t)((b[1] << 12) | (b[2] << 4))``."""
    x &= 0xFFFF
    return x - 0x10000 if x & 0x8000 else x


def s32(x: int) -> int:
    """C cast to ``int32_t``."""
    x &= 0xFFFFFFFF
    return x - 0x100000000 if x & 0x80000000 else x


def f32(x: float) -> float:
    """Round a Python float to IEEE single precision (C ``float``), e.g. ``f32(temp_raw * f32(0.1))``."""
    try:
        return struct.unpack("f", struct.pack("f", x))[0]
    except OverflowError:
        return float("inf") if x > 0 else float("-inf")


# ---------------------------------------------------------------------------------------------------- reflection
_REV8 = bytes(int("{:08b}".format(i)[::-1], 2) for i in range(256))


def reverse8(x: int) -> int:
    """Reverse (reflect) the bits of a byte."""
    return _REV8[x & 0xFF]


def reverse32(x: int) -> int:
    """Reverse the bits of a 32 bit word (as C ``reverse32``: byte order is also reversed so the whole word is mirrored)."""
    x &= 0xFFFFFFFF
    return (_REV8[x & 0xFF] << 24) | (_REV8[(x >> 8) & 0xFF] << 16) | (_REV8[(x >> 16) & 0xFF] << 8) | _REV8[x >> 24]


def reflect_bytes(message, num_bytes: int) -> None:
    """Reflect (reverse LSB to MSB) each byte of ``message[:num_bytes]`` in place."""
    for i in range(num_bytes):
        message[i] = _REV8[message[i]]


def reflect4(x: int) -> int:
    """Reflect each nibble of a byte, preserving the nibble order."""
    x = ((x & 0xCC) >> 2) | ((x & 0x33) << 2)
    x = ((x & 0xAA) >> 1) | ((x & 0x55) << 1)
    return x & 0xFF


def reflect_nibbles(message, num_bytes: int) -> None:
    """Reflect each nibble of ``message[:num_bytes]`` in place."""
    for i in range(num_bytes):
        message[i] = reflect4(message[i])


# ---------------------------------------------------------------------------------------------------- extraction
def _g(message, i: int) -> int:
    """Byte access that reads 0 past the end (the C code reads into the zeroed bitbuffer)."""
    return message[i] if i < len(message) else 0


def extract_nibbles_4b1s(message, offset_bits: int, num_bits: int, dst) -> int:
    """Unstuff nibbles with a 1-bit separator (4B1S) into ``dst`` (one nibble per byte). Returns the nibble count."""
    ret = 0
    while num_bits >= 5:
        bits = (_g(message, offset_bits // 8) << 8) | _g(message, offset_bits // 8 + 1)
        bits >>= 11 - (offset_bits % 8)
        if (bits & 1) != 1:
            break  # stuff-bit error
        dst[ret] = (bits >> 1) & 0xF
        ret += 1
        offset_bits += 5
        num_bits -= 5
    return ret


def extract_bytes_uart_8n1(message, offset_bits: int, num_bits: int, dst) -> int:
    """UART 8n1 (10-to-8) decode: start bit 0, no parity, stop bit 1, LSB first. Returns the byte count."""
    ret = 0
    while num_bits >= 10:
        startb = _g(message, offset_bits // 8) >> (7 - (offset_bits % 8))
        offset_bits += 1
        datab = _g(message, offset_bits // 8)
        if offset_bits % 8:
            datab = (_g(message, offset_bits // 8) << 8) | _g(message, offset_bits // 8 + 1)
            datab >>= 8 - (offset_bits % 8)
        offset_bits += 8
        stopb = _g(message, offset_bits // 8) >> (7 - (offset_bits % 8))
        offset_bits += 1
        if (startb & 1) != 0:
            break
        if (stopb & 1) != 1:
            break
        dst[ret] = _REV8[datab & 0xFF]
        ret += 1
        num_bits -= 10
    return ret


def extract_bytes_uart_8n2(message, offset_bits: int, num_bits: int, dst) -> int:
    """UART 8n2 (11-to-8) decode, skips 1 bits until the first start bit. Returns the byte count."""
    ret = 0
    while num_bits > 11:
        startb = _g(message, offset_bits // 8) >> (7 - (offset_bits % 8))
        if (startb & 1) == 0:
            break
        offset_bits += 1
        num_bits -= 1
    while num_bits >= 11:
        startb = _g(message, offset_bits // 8) >> (7 - (offset_bits % 8))
        offset_bits += 1
        datab = _g(message, offset_bits // 8)
        if offset_bits % 8:
            datab = (_g(message, offset_bits // 8) << 8) | _g(message, offset_bits // 8 + 1)
            datab >>= 8 - (offset_bits % 8)
        offset_bits += 8
        stopb1 = _g(message, offset_bits // 8) >> (7 - (offset_bits % 8))
        offset_bits += 1
        stopb2 = _g(message, offset_bits // 8) >> (7 - (offset_bits % 8))
        offset_bits += 1
        if (startb & 1) != 0:
            break
        if (stopb1 & 1) != 1:
            break
        if (stopb2 & 1) != 1:
            break
        dst[ret] = _REV8[datab & 0xFF]
        ret += 1
        num_bits -= 11
    return ret


def extract_bytes_uart_8o1(message, offset_bits: int, num_bits: int, dst) -> int:
    """UART 8o1 (11-to-8) decode: start bit 1, odd parity, stop bit 0, MSB first. Returns the byte count."""
    ret = 0
    while num_bits >= 11:
        startb = _g(message, offset_bits // 8) >> (7 - (offset_bits % 8))
        offset_bits += 1
        datab = _g(message, offset_bits // 8)
        if offset_bits % 8:
            datab = (_g(message, offset_bits // 8) << 8) | _g(message, offset_bits // 8 + 1)
            datab >>= 8 - (offset_bits % 8)
        offset_bits += 8
        parityb = _g(message, offset_bits // 8) >> (7 - (offset_bits % 8))
        offset_bits += 1
        stopb = _g(message, offset_bits // 8) >> (7 - (offset_bits % 8))
        offset_bits += 1
        data_parity = parity8(datab & 0xFF)
        if (startb & 1) != 1:
            break
        if (parityb & 1) != data_parity:
            break
        if (stopb & 1) != 0:
            break
        dst[ret] = datab & 0xFF
        ret += 1
        num_bits -= 11
    return ret


def _symbol_match(message, offset_bits: int, num_bits: int, symbol: int) -> int:
    symbol_len = symbol & 0x1F
    if num_bits < symbol_len:
        return 0
    for pos in range(symbol_len):
        m_pos = offset_bits + pos
        m_bit = _g(message, m_pos // 8) >> (7 - (m_pos % 8))
        s_bit = symbol >> (31 - pos)
        if (m_bit & 1) != (s_bit & 1):
            return 0
    return symbol_len


def extract_bits_symbols(message, offset_bits: int, num_bits: int, zero: int, one: int, sync: int, dst) -> int:
    """Decode symbols to bits. ``zero`` / ``one`` / ``sync`` are symbols with the bits MSB aligned and the count in
    the low 5 bits (``0xA0000000 | 3`` = bits 101). ``dst`` must be a zeroed mutable buffer. Returns the bit count."""
    zero_len = zero & 0x1F
    one_len = one & 0x1F
    sync_len = sync & 0x1F
    dst_len = 0
    while num_bits >= 1:
        if _symbol_match(message, offset_bits, num_bits, sync):
            offset_bits += sync_len
            num_bits -= sync_len
        elif _symbol_match(message, offset_bits, num_bits, zero):
            offset_bits += zero_len
            num_bits -= zero_len
            dst_len += 1
        elif _symbol_match(message, offset_bits, num_bits, one):
            offset_bits += one_len
            num_bits -= one_len
            dst[dst_len // 8] |= 0x80 >> (dst_len % 8)
            dst_len += 1
        else:
            break
    return dst_len


# --------------------------------------------------------------------------------------------------------- CRCs
def crc4(message, nbytes: int, polynomial: int, init: int) -> int:
    """CRC-4 (polynomial and init are 4 bit values)."""
    remainder = (init & 0xFF) << 4
    poly = (polynomial & 0xFF) << 4
    for i in range(nbytes):
        remainder ^= message[i]
        for _ in range(8):
            if remainder & 0x80:
                remainder = (remainder << 1) ^ poly
            else:
                remainder = remainder << 1
    return (remainder >> 4) & 0x0F


def crc7(message, nbytes: int, polynomial: int, init: int) -> int:
    """CRC-7 (polynomial and init are 7 bit values)."""
    remainder = (init & 0xFF) << 1
    poly = (polynomial & 0xFF) << 1
    for i in range(nbytes):
        remainder ^= message[i]
        for _ in range(8):
            if remainder & 0x80:
                remainder = (remainder << 1) ^ poly
            else:
                remainder = remainder << 1
    return (remainder >> 1) & 0x7F


@lru_cache(maxsize=256)
def _crc8_table(poly: int):
    t = []
    for i in range(256):
        r = i
        for _ in range(8):
            r = ((r << 1) ^ poly) & 0xFF if r & 0x80 else (r << 1) & 0xFF
        t.append(r)
    return tuple(t)


def crc8(message, nbytes: int, polynomial: int, init: int) -> int:
    """Generic CRC-8: MSB first, ``polynomial`` from x^7 to x^0 (x^8 implied), e.g. 0x31 = x8+x5+x4+1."""
    t = _crc8_table(polynomial & 0xFF)
    r = init & 0xFF
    for i in range(nbytes):
        r = t[r ^ message[i]]
    return r


@lru_cache(maxsize=256)
def _crc8le_table(poly_rev: int):
    t = []
    for i in range(256):
        r = i
        for _ in range(8):
            r = (r >> 1) ^ poly_rev if r & 1 else r >> 1
        t.append(r)
    return tuple(t)


def crc8le(message, nbytes: int, polynomial: int, init: int) -> int:
    """"Little-endian" CRC-8: input and output are reflected (LSB shifted in first); ``polynomial`` and ``init``
    are given in the normal (non reflected) form."""
    t = _crc8le_table(_REV8[polynomial & 0xFF])
    r = _REV8[init & 0xFF]
    for i in range(nbytes):
        r = t[r ^ message[i]]
    return r


@lru_cache(maxsize=256)
def _crc16lsb_table(poly: int):
    t = []
    for i in range(256):
        r = i
        for _ in range(8):
            r = (r >> 1) ^ poly if r & 1 else r >> 1
        t.append(r)
    return tuple(t)


def crc16lsb(message, nbytes: int, polynomial: int, init: int) -> int:
    """CRC-16 LSB: input and output are reflected, ``polynomial`` and ``init`` must already be reflected."""
    t = _crc16lsb_table(polynomial & 0xFFFF)
    r = init & 0xFFFF
    for i in range(nbytes):
        r = (r >> 8) ^ t[(r ^ message[i]) & 0xFF]
    return r


@lru_cache(maxsize=256)
def _crc16_table(poly: int):
    t = []
    for i in range(256):
        r = i << 8
        for _ in range(8):
            r = ((r << 1) ^ poly) & 0xFFFF if r & 0x8000 else (r << 1) & 0xFFFF
        t.append(r)
    return tuple(t)


def crc16(message, nbytes: int, polynomial: int, init: int) -> int:
    """Generic CRC-16, MSB first (``polynomial`` 0x1021 = CCITT, 0x8005 = IBM/ARC-style)."""
    t = _crc16_table(polynomial & 0xFFFF)
    r = init & 0xFFFF
    for i in range(nbytes):
        r = ((r << 8) & 0xFFFF) ^ t[((r >> 8) ^ message[i]) & 0xFF]
    return r


def crc16_ccitt(message, nbytes: int, init: int = 0xFFFF) -> int:
    """Convenience: CRC-16/CCITT-FALSE (poly 0x1021, MSB first), i.e. ``crc16(message, nbytes, 0x1021, init)``."""
    return crc16(message, nbytes, 0x1021, init)


# -------------------------------------------------------------------------------------------------- LFSR digests
def lfsr_digest8(message, nbytes: int, gen: int, key: int) -> int:
    """Digest-8 by "LFSR-based Toeplitz hash", bits MSB to LSB."""
    gen &= 0xFF
    key &= 0xFF
    total = 0
    for k in range(nbytes):
        data = message[k]
        for i in range(7, -1, -1):
            if (data >> i) & 1:
                total ^= key
            key = (key >> 1) ^ gen if key & 1 else key >> 1
    return total


def lfsr_digest8_reverse(message, nbytes: int, gen: int, key: int) -> int:
    """Digest-8, message read in reverse byte order, bits MSB to LSB."""
    gen &= 0xFF
    key &= 0xFF
    total = 0
    for k in range(nbytes - 1, -1, -1):
        data = message[k]
        for i in range(7, -1, -1):
            if (data >> i) & 1:
                total ^= key
            key = (key >> 1) ^ gen if key & 1 else key >> 1
    return total


def lfsr_digest8_reflect(message, nbytes: int, gen: int, key: int) -> int:
    """Digest-8, message read in reverse byte order, bits reflected (LSB to MSB), key rolls left."""
    gen &= 0xFF
    key &= 0xFF
    total = 0
    for k in range(nbytes - 1, -1, -1):
        data = message[k]
        for i in range(8):
            if (data >> i) & 1:
                total ^= key
            key = ((key << 1) ^ gen) & 0xFF if key & 0x80 else (key << 1) & 0xFF
    return total


def lfsr_digest16(message, nbytes: int, gen: int, key: int) -> int:
    """Digest-16 by "LFSR-based Toeplitz hash"."""
    gen &= 0xFFFF
    key &= 0xFFFF
    total = 0
    for k in range(nbytes):
        data = message[k]
        for i in range(7, -1, -1):
            if (data >> i) & 1:
                total ^= key
            key = (key >> 1) ^ gen if key & 1 else key >> 1
    return total


# ------------------------------------------------------------------------------------------------------ whitening
def ccitt_whitening(buffer, buffer_size: int) -> None:
    """Apply CCITT data whitening (9-bit LFSR x^9 + x^5 + 1, init 0x1FF) to ``buffer[:buffer_size]`` in place."""
    key_msb = 0x01
    key_lsb = 0xFF
    for pos in range(buffer_size):
        buffer[pos] ^= _REV8[key_lsb]
        for _ in range(8):
            prev = key_msb
            key_msb = (key_lsb & 0x01) ^ ((key_lsb >> 5) & 0x01)
            key_lsb = ((prev << 7) & 0x80) | ((key_lsb >> 1) & 0xFF)


def ibm_whitening(buffer, buffer_size: int) -> None:
    """Apply IBM data whitening (same LFSR, bit-per-bit) to ``buffer[:buffer_size]`` in place."""
    key_msb = 0x01
    key_lsb = 0xFF
    for pos in range(buffer_size):
        buffer[pos] ^= key_lsb
        for _ in range(8):
            prev = key_msb
            key_msb = (key_lsb & 0x01) ^ ((key_lsb >> 5) & 0x01)
            key_lsb = ((key_lsb >> 1) & 0xFF) | ((prev << 7) & 0x80)


# -------------------------------------------------------------------------------------------- parity and sums
def parity8(byte: int) -> int:
    """Bit parity of a byte: 1 = odd, 0 = even."""
    byte &= 0xFF
    byte ^= byte >> 4
    byte &= 0xF
    return (0x6996 >> byte) & 1


def parity_bytes(message, num_bytes: int) -> int:
    """Bit parity of ``message[:num_bytes]``: 1 = odd, 0 = even."""
    result = 0
    for i in range(num_bytes):
        result ^= parity8(message[i])
    return result


def xor_bytes(message, num_bytes: int) -> int:
    """XOR of ``message[:num_bytes]`` (byte wide parity)."""
    result = 0
    for i in range(num_bytes):
        result ^= message[i]
    return result


def add_bytes(message, num_bytes: int) -> int:
    """Sum of ``message[:num_bytes]`` (not truncated, like the C ``int``)."""
    return sum(message[:num_bytes])


def add_nibbles(message, num_bytes: int) -> int:
    """Sum of the nibbles of ``message[:num_bytes]``."""
    result = 0
    for i in range(num_bytes):
        result += (message[i] >> 4) + (message[i] & 0x0F)
    return result
