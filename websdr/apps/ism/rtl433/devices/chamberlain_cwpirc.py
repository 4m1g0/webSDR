"""Chamberlain CWPIRC PIR sensor.

Ported from rtl_433 src/devices/chamberlain_cwpirc.c (GPL-2.0-or-later), Copyright (C) 2023 Bruno OCTAU, Copyright (C) 2026 Benjamin Larsson.

Two 40-bit messages (00 xx.. / 01 yy..) after the 55 2D D4 preamble, CRC-16/XMODEM, each half using the Security+ 2.0
joint-message permutation (order nibble, invert nibble, 30 bits of interleaved base-3 triplets).
"""
from ..bit_util import crc16, reverse32, u32
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

# mirrors secplus_v2.c's invert table (Security+ 2.0 payload permutation)
_INVERT = {
    0x00: (1, 1, 0), 0x01: (0, 1, 0), 0x02: (0, 0, 1), 0x04: (1, 1, 1), 0x05: (1, 0, 1), 0x0a: (1, 0, 1),
    0x06: (0, 1, 1), 0x08: (1, 0, 0), 0x09: (0, 0, 0),
}
# mirrors secplus_v2.c's order table
_ORDER = {
    0x06: (2, 1, 0), 0x09: (2, 1, 0), 0x08: (1, 2, 0), 0x04: (1, 2, 0), 0x01: (2, 0, 1), 0x00: (0, 2, 1),
    0x05: (1, 0, 2), 0x02: (0, 1, 2), 0x0a: (0, 1, 2),
}


def cwpirc_half_decode(h, roll):
    """Decode one 40-bit message half (``secplus_v2_decode_v2_half``). ``roll`` (list of 9) gets the rolling
    trits. Returns the 20-bit fixed value or None if the order/invert nibble or a rolling trit is invalid."""
    h40 = (h[0] << 32) | (h[1] << 24) | (h[2] << 16) | (h[3] << 8) | h[4]
    order_invert = (h40 >> 30) & 0xff
    order = order_invert >> 4
    invert = order_invert & 0x0f
    x = h40 & 0x3fffffff  # 30 bit interleaved data

    p0 = p1 = p2 = 0
    for i in range(10):
        p2 ^= (x & 1) << i
        x >>= 1
        p1 ^= (x & 1) << i
        x >>= 1
        p0 ^= (x & 1) << i
        x >>= 1

    inv = _INVERT.get(invert)
    if inv is None:
        return None
    if inv[0]:
        p0 = (~p0) & 0x3ff
    if inv[1]:
        p1 = (~p1) & 0x3ff
    if inv[2]:
        p2 = (~p2) & 0x3ff

    vals = (p0, p1, p2)
    o = _ORDER.get(order)
    if o is None:
        return None
    p0 = vals[o[0]]
    p1 = vals[o[1]]
    p2 = vals[o[2]]

    for i in range(4):
        roll[i] = (order_invert >> (6 - 2 * i)) & 0x03
        if roll[i] == 3:
            return None
    for i in range(5):
        roll[4 + i] = (p2 >> (8 - 2 * i)) & 0x03
        if roll[4 + i] == 3:
            return None

    return (p0 << 10) | p1


@device(key="chamberlain_cwpirc", name="Chamberlain CWPIRC PIR Sensor", modulation=FSK_PULSE_PCM, short_width=25,
        long_width=25, reset_limit=500, fields=["model", "id", "battery_ok", "rolling", "mic"])
def chamberlain_cwpirc_decode(decoder, bitbuffer):
    fn = "chamberlain_cwpirc_decode"
    preamble = bytes([0x55, 0x2D, 0xD4])

    if bitbuffer.num_rows != 1:
        decoder.logf(2, fn, "Expected 1 Row, here %d", bitbuffer.num_rows)
        return DECODE_ABORT_EARLY

    bits = bitbuffer.bits_per_row[0]
    if bits < 136:  # too small
        decoder.logf(2, fn, "less than 136 bits, %d is too short", bits)
        return DECODE_ABORT_LENGTH

    search_pos = bitbuffer.search(0, 0, preamble, len(preamble) * 8)
    if search_pos >= bits:
        decoder.logf(2, fn, "Preamble not found")
        return DECODE_ABORT_EARLY

    b = bytearray(14)
    got_frame = False
    # the demod occasionally lands the preamble match a bit or two off from
    # the true frame start; brute-force nearby offsets, gated by the CRC
    for shift in range(5):
        pos = search_pos + len(preamble) * 8 + shift
        if pos + len(b) * 8 > bits:
            break
        bitbuffer.extract_bytes(0, pos, b, len(b) * 8)
        if b[0] != 0 or b[6] != 1:
            continue
        if crc16(b, 14, 0x1021, 0x0000) != 0:
            continue
        got_frame = True
        break

    if not got_frame:
        decoder.log(2, fn, "Message 0/1 not found or CRC error")
        return DECODE_FAIL_MIC

    roll0 = [0] * 9
    roll1 = [0] * 9
    fixed0 = cwpirc_half_decode(b[1:6], roll0)
    fixed1 = cwpirc_half_decode(b[7:12], roll1) if fixed0 is not None else None
    if fixed0 is None or fixed1 is None:
        decoder.log(2, fn, "payload permutation invalid")
        return DECODE_FAIL_SANITY

    fixed = (fixed0 << 20) | fixed1
    battery_low = (fixed & 0x20) != 0
    canonical_id = fixed & ~0x20

    # reassemble the 9+9 base-3 rolling trits into a 28 bit counter
    rolling_digits = [0] * 18
    rolling_digits[0] = roll1[8]
    rolling_digits[1] = roll0[8]
    rolling_digits[2:6] = roll1[4:8]
    rolling_digits[6:10] = roll0[4:8]
    rolling_digits[10:14] = roll1[0:4]
    rolling_digits[14:18] = roll0[0:4]

    rolling_temp = 0
    for i in range(18):
        rolling_temp = u32(rolling_temp * 3 + rolling_digits[i])
    rolling = reverse32(rolling_temp) >> 4

    id_str = "%010x" % canonical_id

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Chamberlain-CWPIRC",
        "id", "", DATA_STRING, id_str,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "rolling", "Rolling", DATA_INT, rolling,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
