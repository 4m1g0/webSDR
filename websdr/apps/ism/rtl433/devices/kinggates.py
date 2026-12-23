"""King Gates Stylo 4k rolling code gate remotes.

Ported from rtl_433 src/devices/kinggates.c (GPL-2.0-or-later), Copyright (C) 2026 Cristi Libotean <eblis102@gmail.com>.

The hop code is KeeLoq encrypted. 89 bits per message, LSB first, fix part then hop part:
    SSSSSSSSSSSSSSSS 1 BBBB SSSSSSSSSSSSSSSS 0000000000000000 HHHHHHHHHHHHHHHHHHHHHHHHHHHHHHHH 0000
There is no integrity check, the constant bits and two identical messages are required.
"""
from ..bitbuffer import bitrow_get_bit
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="kinggates_stylo4k", name="King Gates Stylo 4k gate remotes", modulation=OOK_PULSE_PWM, short_width=400,
        long_width=1100, gap_limit=2000, reset_limit=12000, tolerance=200, disabled=1,
        fields=["model", "id", "button", "encrypted"])
def kinggates_stylo4k_decode(decoder, bitbuffer):
    bitbuffer.invert()
    row = bitbuffer.find_repeated_row(2, 89)
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] != 89:
        return DECODE_ABORT_LENGTH
    br = bitbuffer.bb[row]
    # Fix part, 53 bits LSB first
    fix = 0
    for i in range(53):
        fix |= bitrow_get_bit(br, i) << i
    # Hop part, 32 bits LSB first, then 4 zero bits
    hop = 0
    for i in range(32):
        hop |= bitrow_get_bit(br, 53 + i) << i
    hop_end = 0
    for i in range(85, 89):
        hop_end |= bitrow_get_bit(br, i)
    # Constant bits
    if not ((fix >> 16) & 1) or (fix >> 37) != 0 or hop_end != 0:
        return DECODE_FAIL_SANITY
    serial = (((fix >> 21) & 0xffff) << 16) | (fix & 0xffff)
    button = (fix >> 17) & 0xf
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "KingGates-Stylo4k",
        "id", "", DATA_STRING, "%08X" % serial,
        "button", "Button", DATA_FORMAT, "%x", DATA_INT, button,
        "encrypted", "", DATA_STRING, "%08X" % hop))
    return 1
