"""Decoder for Martec MPLCD ceiling fan remotes.

Ported from rtl_433 src/devices/martec_mplcd.c (GPL-2.0-or-later), Copyright (C) 2024 Don Ashdown.

22 bits: PPPP IIII DDDDDDD SS U CCCC (preamble 0x8, channel ID reflected+inverted, dimmer, speed, unknown, nibble sum).
"""
from ..bit_util import add_nibbles, reflect4
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_SPEED_NAMES = ["off", "high", "medium", "low"]


@device(key="martec_mplcd", name="Martec MPLCD Ceiling Fan Remote", modulation=OOK_PULSE_PWM, short_width=292,
        long_width=648, gap_limit=850, reset_limit=12000, fields=["model", "id", "dimmer", "speed", "mic"])
def martec_mplcd_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(2, 22)
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] > 22:
        return DECODE_ABORT_LENGTH

    bytes_ = bytearray(3)  # Max number of bytes is 3
    bitbuffer.extract_bytes(row, 1, bytes_, 21)  # Extract 21 bits starting from bit 1

    # Calculate nibble sum and compare
    checksum = add_nibbles(bytes_, 2)
    checksum &= 0x0f
    cks = (bytes_[2] >> 3) & 0x0f
    if checksum != cks:  # Sum is in byte 2
        decoder.logf(2, "martec_mplcd_decode", "Checksum failure: expected %x, got %x", cks, checksum)
        return DECODE_FAIL_MIC

    # The 4-bit checksum is trivially satisfied by an all-zero payload, a degenerate state no real remote produces.
    if bytes_[0] == 0 and bytes_[1] == 0:
        decoder.log(2, "martec_mplcd_decode", "DECODE_FAIL_SANITY all-zero payload")
        return DECODE_FAIL_SANITY

    channel = (~bytes_[0] >> 1) & 0x0f
    channel = reflect4(channel)
    dimmer = (bytes_[0] & 0x01) << 6
    # Dimmer ranges from 1 to 41 with 1 being full brightness
    dimmer += (bytes_[1] >> 2) & 0x3f
    # Map dimmer to a continuous range from 0 to 41 with 0 being off and 41 being full brightness
    if dimmer > 0:
        dimmer = 42 - dimmer
    speed = bytes_[1] & 0x03

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Martec-MPLCD",
        "id", "", DATA_INT, channel,
        "dimmer", "", DATA_INT, dimmer,
        "speed", "", DATA_STRING, _SPEED_NAMES[speed],
        "mic", "", DATA_STRING, "CHECKSUM"))
    return 1
