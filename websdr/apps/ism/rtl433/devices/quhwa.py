"""Quhwa HS1527.

Ported from rtl_433 src/devices/quhwa.c (GPL-2.0-or-later), Copyright (C) 2016 Ask Jakobsen.

Tested devices: QH-C-CE-3V (compatible with QH-832AC), also sold as "1 by One" wireless doorbell, Legrand wireless
doorbells.
"""
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY,
                         OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="quhwa", name="Quhwa", modulation=OOK_PULSE_PWM, short_width=360, long_width=1070, reset_limit=6600,
        gap_limit=1200, sync_width=0, tolerance=80, fields=["model", "id"])
def quhwa_callback(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(5, 18)
    if r < 0:
        return DECODE_ABORT_EARLY

    b = bitbuffer.bb[r]

    # No need to decode/extract values for simple test
    if not b[0] and not b[1] and not b[2]:
        decoder.log(2, "quhwa_callback", "DECODE_FAIL_SANITY data all 0x00")
        return DECODE_FAIL_SANITY

    b[0] = ~b[0] & 0xFF
    b[1] = ~b[1] & 0xFF
    b[2] = ~b[2] & 0xFF

    if bitbuffer.bits_per_row[r] != 18 or (b[1] & 0x03) != 0x03 or (b[2] & 0xC0) != 0xC0:
        return DECODE_ABORT_LENGTH

    id_ = (b[0] << 8) | b[1]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Quhwa-Doorbell",
        "id", "ID", DATA_INT, id_))
    return 1
