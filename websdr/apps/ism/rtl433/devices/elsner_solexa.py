"""Elsner Solexa 230V wind/light/temperature handset and sensor.

Ported from rtl_433 src/devices/elsner_solexa.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

FSK, Manchester coded with a fixed leading zero bit (chip width ~11 us), 868.2 MHz. After a long alternating preamble
and the anchor byte 0x0a comes the on-air frame: 4 byte sync, 32 byte payload, CRC-16 (poly 0x1021, init 0x68b3) over the
36 preceding on-air bytes. The bits are whitened by G(x) = x^7 + x^5 + 1. See the C source for the reverse engineered
rolling-state / counter / command-token model (the default FSK detector did not recover messages, ``-Y minmax`` was needed).
"""
from ..bit_util import crc16, parity8, u8, u16
from ..constants import (DATA_COND, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         FSK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


def elsner_spread(x, k):
    """spread_k(x) = ((x<<k)&0xff) | (x.b0 ? (2^k - 1) : 0)"""
    v = (x << k) & 0xff
    if x & 1:
        v |= u8((1 << k) - 1)
    return v


def elsner_step(prev, base, old, new_):
    """One state-code transition step."""
    return u8(elsner_spread(prev, 1) + base + new_ - old)


def elsner_descramble(in_, out, nbytes):
    """Self-synchronizing transform G(x) = x^7 + x^5 + 1: plain[n] = onair[n] ^ onair[n-5] ^ onair[n-7], MSB first."""
    nbits = nbytes * 8
    for i in range(nbytes):
        out[i] = 0
    for n in range(nbits):
        bit = (in_[n // 8] >> (7 - (n % 8))) & 1
        if n - 5 >= 0:
            bit ^= (in_[(n - 5) // 8] >> (7 - ((n - 5) % 8))) & 1
        if n - 7 >= 0:
            bit ^= (in_[(n - 7) // 8] >> (7 - ((n - 7) % 8))) & 1
        out[n // 8] |= bit << (7 - (n % 8))


def elsner_lag7(in_, out, nbytes):
    """q[n] = onair[n] ^ onair[n-7], MSB first; used only to locate the family/branch selector bits."""
    nbits = nbytes * 8
    for i in range(nbytes):
        out[i] = 0
    for n in range(nbits):
        bit = (in_[n // 8] >> (7 - (n % 8))) & 1
        if n - 7 >= 0:
            bit ^= (in_[(n - 7) // 8] >> (7 - ((n - 7) % 8))) & 1
        out[n // 8] |= bit << (7 - (n % 8))


_COMMAND_NAMES = {0xcc00: "close", 0xbb00: "open", 0xbd00: "stop_or_release", 0x00ef: "automode_a",
                  0x00e3: "automode_b", 0xaac0: "filler", 0xa9c0: "automode_companion"}


def elsner_command_name(token):
    """Map a state-normalized command token to a label; None for an unrecognized token."""
    return _COMMAND_NAMES.get(token)


@device(key="elsner_solexa", name="Elsner Solexa 230V", modulation=FSK_PULSE_MANCHESTER_ZEROBIT, short_width=11,
        long_width=11, reset_limit=25,
        fields=["model", "id", "rolling", "counter", "command", "data", "mic"])
def elsner_solexa_decode(decoder, bitbuffer):
    row = 0  # we expect a single row only
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    anchor = bytes([0x0a])
    pos = bitbuffer.search(row, 0, anchor, 8) + 8
    len_ = bitbuffer.bits_per_row[row]
    if pos >= len_ or len_ - pos < 38 * 8:
        return DECODE_ABORT_LENGTH

    b = bytearray(38)
    bitbuffer.extract_bytes(row, pos, b, len(b) * 8)

    # CRC-16 is over the on-air (scrambled) bytes; this is the integrity gate.
    crc_calc = crc16(b, 36, 0x1021, 0x68b3)
    crc_msg = (b[36] << 8) | b[37]
    if crc_calc != crc_msg:
        return DECODE_FAIL_MIC

    # Remove the fixed transform for the constant sync/id marker (0xc945a400) and an opaque diagnostic payload.
    p = bytearray(36)
    elsner_descramble(b, p, 36)
    id_str = "%02x%02x%02x%02x" % (p[0], p[1], p[2], p[3])
    payload_str = "".join("%02x" % p[4 + i] for i in range(32))

    # Parse and validate the raw on-air p0..p10 rolling-state model. Raw payload byte p_k is b[4 + k].
    rp0 = b[4]
    param_ok = int(b[7] == ((elsner_spread(rp0, 3) + 0x48) & 0xff)
                   and b[8] == ((elsner_spread(rp0, 4) + 0xd0) & 0xff)
                   and b[9] == ((elsner_spread(rp0, 5) + 0xa0) & 0xff))
    counter = (b[5] - elsner_spread(rp0, 1)) & 0xff
    if not param_ok:
        decoder.log(1, "elsner_solexa_decode", "p0-p10 rolling-state model did not validate")
    rolling_str = "%02x" % rp0

    # Locate the family/branch selector bits and, for the one confirmed family, the state-normalized command token.
    q = bytearray(36)
    elsner_lag7(b, q, 36)
    family1 = (q[4 + 3] >> 4) & 1
    command = None
    if param_ok and family1:
        branch1 = (q[4 + 17] >> 2) & 1
        l12 = parity8(rp0 & 0xf9)
        l13 = parity8(rp0 & 0xfd)
        l14 = 1 ^ parity8(rp0 & 0xff)
        l17 = parity8(rp0 & 0xfe)
        l18 = 1 ^ parity8(rp0 & 0xff)
        l19 = parity8(rp0 & 0xfe)
        if not branch1:
            exp0 = elsner_step(b[4 + 12], 0x6a, l12, l13)
            exp1 = elsner_step(exp0, 0x30, l13, l14)
            obs0 = b[4 + 13]
            obs1 = b[4 + 14]
        else:
            exp0 = elsner_step(b[4 + 17], 0x30, l17, l18)
            exp1 = elsner_step(exp0, 0x30, l18, l19)
            obs0 = b[4 + 18]
            obs1 = b[4 + 19]
        token = u16((((obs0 - exp0) & 0xff) << 8)) | ((obs1 - exp1) & 0xff)
        command = elsner_command_name(token)

    data = data_make(
        "model", "", DATA_STRING, "Elsner-Solexa",
        "id", "Sync/ID", DATA_STRING, id_str,
        "rolling", "Rolling state", DATA_COND, param_ok, DATA_STRING, rolling_str,
        "counter", "Counter", DATA_COND, param_ok, DATA_INT, counter,
        "command", "Command", DATA_COND, command is not None, DATA_STRING, command if command else "",
        "data", "Data", DATA_STRING, payload_str,
        "mic", "Integrity", DATA_STRING, "CRC",
        None)
    decoder.output_data(data)
    return 1
