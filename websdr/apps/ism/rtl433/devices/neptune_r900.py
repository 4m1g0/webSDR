"""Neptune R900 flow meter decoder.

Ported from rtl_433 src/devices/neptune_r900.c (GPL-2.0-or-later), Copyright (C) 2022 Jeffrey S. Ruby.

PPM (1 = 30 us pulse, 0 = 30 us gap); preamble 0x55555555a9666965 (shifted by one bit), 168 raw bits of base-6 chips that
are decoded into 104 bits of payload. Two meter families share the frame and differ in how the 24-bit consumption field is
read: plain binary (with 3 Wrap bits) or six BCD digits (Neptune-R900BCD).
"""
from ..bit_util import u32
from ..bitbuffer import BitBuffer, bitrow_get_byte
from ..constants import (DATA_COND, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device

MAP16TO6 = [-1, -1, -1, 0, -1, 1, 2, -1, -1, 5, 4, -1, 3, -1, -1, -1]

NEPTUNE_CONSUMPTION_BINARY = 0  # plain binary, Wrap holds the high bits
NEPTUNE_CONSUMPTION_BCD = 1     # six packed BCD digits

_FIELDS = ["model", "id", "unkn1", "metertype", "unkn2", "nouse", "backflow", "consumption", "leak", "leaknow", "extra"]


def decode_5to8(bytes_, base6_dec):
    # is there a better way to convert groups of 5 bits to groups of 8 bits?
    for i in range(21):
        data = base6_dec[i]
        bytes_.add_bit((data >> 4) & 0x01)
        bytes_.add_bit((data >> 3) & 0x01)
        bytes_.add_bit((data >> 2) & 0x01)
        bytes_.add_bit((data >> 1) & 0x01)
        bytes_.add_bit((data >> 0) & 0x01)


def neptune_r900_decode_common(decoder, bitbuffer, consumption_encoding):
    is_bcd = consumption_encoding == NEPTUNE_CONSUMPTION_BCD

    # partial preamble and sync word shifted by 1 bit
    preamble = bytes([0x55, 0x55, 0x55, 0xa9, 0x66, 0x69, 0x65])
    preamble_length = len(preamble) * 8

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_LENGTH

    # Search for preamble and sync-word
    start_pos = bitbuffer.search(0, 0, preamble, preamble_length)

    if start_pos + preamble_length + 168 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH

    # No preamble detected
    if start_pos == bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY

    decoder.logf(1, "neptune_r900_decode_common", "%s detected, buffer is %d bits length", decoder.name,
                 bitbuffer.bits_per_row[0])

    bb = bitbuffer.bb[0]
    bytes_ = BitBuffer()
    base6_dec = [0] * 21
    count = 0

    # Each group of four of these chips must be interpreted as a digit in base 6
    # 0011 -> 0, 0101 -> 1, 0110 -> 2, 1100 -> 3, 1010 -> 4, 1001 -> 5
    for k in range(start_pos + preamble_length, start_pos + preamble_length + 168, 8):
        byte = bitrow_get_byte(bb, k)
        high_nibble = MAP16TO6[(byte >> 4) & 0xF]
        low_nibble = MAP16TO6[byte & 0xF]

        if high_nibble < 0 or low_nibble < 0:
            return DECODE_ABORT_EARLY

        base6_dec[count] = (6 * high_nibble) + low_nibble
        count += 1

    # convert the base6 integers above into binary bits for decoding data
    decode_5to8(bytes_, base6_dec)
    b = bytearray(13)  # 104 bits
    bytes_.extract_bytes(0, 0, b, len(b) * 8)

    # meter_id 32 bits
    meter_id = u32((b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3])
    unkn1 = b[4] >> 4
    metertype = b[4] & 0x0F
    unkn2 = b[5] >> 5
    nouse = ((b[5] >> 1) & 0x0F) >> 1
    backflow = b[5] & 0x03
    # Consumption 24 bits + 3-bit Wrap on Non-BCD meters
    consumption = ((b[9] >> 5) << 24) | (b[6] << 16) | (b[7] << 8) | b[8]
    if is_bcd:
        # The same 24 bits hold six BCD digits; the Wrap bits are unused.
        # A nibble above 9 cannot be BCD, so this is not a BCD meter.
        bcd = 0
        for i in range(5, -1, -1):
            digit = (consumption >> (4 * i)) & 0x0F
            if digit > 9:
                return DECODE_ABORT_EARLY
            bcd = bcd * 10 + digit
        consumption = bcd
    leak = ((b[9] >> 1) & 0x0F) >> 1
    leaknow = b[9] & 0x03
    extra = "%02x%02x%02x" % (b[10], b[11], b[12])

    decoder.output_data(data_make(
        "model", "", DATA_COND, is_bcd, DATA_STRING, "Neptune-R900BCD",
        "model", "", DATA_COND, not is_bcd, DATA_STRING, "Neptune-R900",
        "id", "", DATA_INT, meter_id,
        "unkn1", "", DATA_INT, unkn1,
        "metertype", "", DATA_INT, metertype,
        "unkn2", "", DATA_INT, unkn2,
        "nouse", "", DATA_INT, nouse,
        "backflow", "", DATA_INT, backflow,
        "consumption", "", DATA_INT, consumption,
        "leak", "", DATA_INT, leak,
        "leaknow", "", DATA_INT, leaknow,
        "extra", "", DATA_STRING, extra))

    # Return 1 if message successfully decoded
    return 1


@device(key="neptune_r900", name="Neptune R900 flow meters", modulation=OOK_PULSE_PCM, short_width=30, long_width=30,
        reset_limit=320,  # a bit longer than packet gap
        fields=_FIELDS)
def neptune_r900_decode(decoder, bitbuffer):
    return neptune_r900_decode_common(decoder, bitbuffer, NEPTUNE_CONSUMPTION_BINARY)


@device(key="neptune_r900bcd", name="Neptune R900 BCD flow meters", modulation=OOK_PULSE_PCM, short_width=30,
        long_width=30, reset_limit=320,
        disabled=1,  # enable only on a BCD meter, it overlaps Neptune-R900
        fields=_FIELDS)
def neptune_r900bcd_decode(decoder, bitbuffer):
    return neptune_r900_decode_common(decoder, bitbuffer, NEPTUNE_CONSUMPTION_BCD)
