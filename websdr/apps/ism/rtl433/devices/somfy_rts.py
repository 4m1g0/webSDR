"""Somfy RTS.

Ported from rtl_433 src/devices/somfy_rts.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import xor_bytes
from ..bitbuffer import BitBuffer
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device

CONTROL_STRS = (
    "? (0)", "My (1)", "Up (2)", "My + Up (3)", "Down (4)", "My + Down (5)", "Up + Down (6)",
    "My + Up + Down (7)", "Prog (8)", "Sun + Flag (9)", "Flag (10)", "? (11)", "? (12)", "? (13)", "? (14)",
    "? (15)",
)

SEED_STRS = (
    "? (0)", "? (1)", "? (2)", "? (3)", "? (4)", "Stop (5)", "Up (6)", "? (7)", "Down (8)", "? (9)", "? (10)",
    "? (11)", "Prog (12)", "? (13)", "? (14)", "? (15)",
)

# full retransmission pattern is {65}f0f0f0f0f0f0f0ff0
# some devices only have 49 bit preamble, don't require the first 16 bit
PREAMBLE_PATTERN_LONG = bytes([0xf0, 0xf0, 0xf0, 0xf0, 0xf0, 0xff, 0x00])
PREAMBLE_LENGTH_LONG = 49
# alternate pattern if the bitrate wrongly shortens the 8x 1's to 7x.
PREAMBLE_PATTERN_RATE = bytes([0xf0, 0xf0, 0xf0, 0xf0, 0xf0, 0xfe, 0x00])
PREAMBLE_LENGTH_RATE = 48
# full fist transmission pattern after sync is {25}f0f0ff0
PREAMBLE_PATTERN_SHORT = bytes([0xf0, 0xf0, 0xff, 0x00])
PREAMBLE_LENGTH_SHORT = 25


@device(key="somfy_rts", name="Somfy RTS", modulation=OOK_PULSE_PCM, short_width=604, long_width=604,
        gap_limit=3000, reset_limit=10000, tolerance=20,
        fields=["model", "id", "control", "counter", "retransmission", "mic"])
def somfy_rts_decode(decoder, bitbuffer):
    is_retransmission = 0
    decode_row = -1
    bitpos = 0

    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] > 170:
            is_retransmission = 1
            bitpos = bitbuffer.search(row, 0, PREAMBLE_PATTERN_LONG, PREAMBLE_LENGTH_LONG) + PREAMBLE_LENGTH_LONG
            # Retry for wrong bitrate if needed
            if bitpos + 56 * 2 > bitbuffer.bits_per_row[row]:
                bitpos = bitbuffer.search(row, 0, PREAMBLE_PATTERN_RATE, PREAMBLE_LENGTH_RATE) + PREAMBLE_LENGTH_RATE
            # Are there at least 56 MC bits in this row?
            if bitpos + 56 * 2 <= bitbuffer.bits_per_row[row]:
                decode_row = row
                break
        elif bitbuffer.bits_per_row[row] > 130:
            is_retransmission = 0
            bitpos = bitbuffer.search(row, 0, PREAMBLE_PATTERN_SHORT, PREAMBLE_LENGTH_SHORT) + PREAMBLE_LENGTH_SHORT
            if bitpos + 56 * 2 <= bitbuffer.bits_per_row[row]:
                decode_row = row
                break

    if decode_row < 0:
        return DECODE_ABORT_EARLY

    # Are there at least 56 MC bits in this row?
    if bitpos + 56 * 2 > bitbuffer.bits_per_row[decode_row]:
        return DECODE_ABORT_LENGTH

    decoded = BitBuffer()
    bitbuffer.manchester_decode(decode_row, bitpos, decoded, 80)
    if decoded.num_rows == 0 or decoded.bits_per_row[0] < 56:
        return DECODE_ABORT_LENGTH

    b = decoded.bb[0]

    # descramble
    for i in range(6, 0, -1):
        b[i] = b[i] ^ b[i - 1]

    # calculate and verify checksum
    chksum_calc = xor_bytes(b, 7)
    chksum_calc = (chksum_calc & 0xf) ^ (chksum_calc >> 4)  # fold to nibble
    if chksum_calc != 0:
        return DECODE_FAIL_MIC

    seed = b[0]
    control = (b[1] & 0xf0) >> 4
    chksum = b[1] & 0xf
    counter = (b[2] << 8) | b[3]
    # assume little endian as multiple addresses used by one remote control increase the address value in little endian
    address = (b[6] << 16) | (b[5] << 8) | b[4]

    # lookup control
    control_str = CONTROL_STRS[control]
    if control == 0xf:
        # TEL-FIX quirk
        control_str = SEED_STRS[seed & 0xf]

    decoder.logf(2, "somfy_rts_decode", "seed=0x%02x, chksum=0x%x", seed, chksum)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Somfy-RTS",
        "id", "", DATA_FORMAT, "%06X", DATA_INT, address,
        "control", "Control", DATA_STRING, control_str,
        "counter", "Counter", DATA_INT, counter,
        "retransmission", "Retransmission", DATA_INT, is_retransmission,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
