"""Silvercrest remote decoder.

Ported from rtl_433 src/devices/silvercrest.c (GPL-2.0-or-later), Copyright (C) 2018 Benjamin Larsson.
"""
from ..constants import DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="silvercrest", name="Silvercrest Remote Control", modulation=OOK_PULSE_PWM, short_width=264,
        long_width=744, reset_limit=12000, gap_limit=5000, fields=["model", "button"])
def silvercrest_callback(decoder, bitbuffer):
    cmd_lu_tab = (2, 3, 0, 1, 4, 5, 7, 6, 0xC, 0xD, 0xF, 0xE, 8, 9, 0xB, 0xA)

    if bitbuffer.bits_per_row[1] != 33:
        return DECODE_ABORT_LENGTH

    # select second row, first might be bad
    b = bitbuffer.bb[1]
    if b[0] == 0x7c and b[1] == 0x26:
        cmd = b[2] & 0xF
        # Validate button
        if (b[3] & 0xF) != cmd_lu_tab[cmd]:
            return DECODE_ABORT_EARLY
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Silvercrest-Remote",
            "button", "", DATA_INT, cmd))
        return 1
    return DECODE_ABORT_EARLY
