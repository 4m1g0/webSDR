"""Astrostart 2000 - Car Remote 372.4 MHz (also Astrostart 3000, FCC ID J5F-TX2000, manufacturer Astroflex).

Ported from rtl_433 src/devices/astrostart_2000.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

Fixed code message, each button press sends three messages. Data layout ``B X IIII cccc``: 8 bit button code, 8 bit
inverse of the button code, 32 bit remote id, 4 bit checksum of the remote id.
"""
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device

_BUTTON_MAP = (
    ("Lock", (0x2b, 0x03, 0x27, 0x0f, 0x35, 0x37)),
    ("Panic", (0x1f, 0x35, 0x0d, 0x25, 0x15, 0x2d)),
    ("Start", (0x13, 0x37, 0x2d, 0x33, 0x3d, 0x3b)),
    ("Stop", (0x2f, 0x0d, 0x33, 0x03, 0x1d, 0x17)),
    ("Trunk", (0x23, 0x25, 0x3d, 0x1d, 0x27, 0x07)),
    ("Unlock", (0x0b, 0x15, 0x3b, 0x17, 0x07, 0x0f)),
    ("Multiple", (0x3F,)),
)


@device(key="astrostart_2000", name="Astrostart 2000 Car Remote (-f 372.4M)", modulation=OOK_PULSE_PPM,
        short_width=326, long_width=526, reset_limit=541, gap_limit=541, tolerance=80,
        fields=["model", "id", "button_code", "button_str", "mic"])
def astrostart_2000_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] != 52:
        return DECODE_ABORT_LENGTH
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    b = bitbuffer.bb[0]

    if b[0] != (~b[1] & 0xff):
        return DECODE_FAIL_MIC

    actual_checksum = b[6] >> 4
    expected_checksum = 0
    for i in range(2, 6):
        expected_checksum = (expected_checksum + (b[i] >> 4)) & 0xf
        expected_checksum = (expected_checksum + b[i]) & 0xf
    if actual_checksum != expected_checksum:
        return DECODE_FAIL_MIC

    # parse id
    id_ = (b[2] << 24) | (b[3] << 16) | (b[4] << 8) | b[5]
    id_str = "%08X" % id_

    # parse button
    button = b[0]
    names = []
    # iterate over the button-to-value map to record which button(s) are pressed
    for name, vals in _BUTTON_MAP:
        if button in vals:
            names.append(name)
    button_str = "; ".join(names) if names else "?"

    decoder.output_data(data_make(
        "model", "model", DATA_STRING, "Astrostart-2000",
        "id", "ID", DATA_STRING, id_str,
        "button_code", "Button Code", DATA_INT, button,
        "button_str", "Button", DATA_STRING, button_str,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
