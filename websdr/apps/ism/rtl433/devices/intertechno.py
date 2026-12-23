"""Intertechno remotes (ITT-1500 / ITR-1500).

Ported from rtl_433 src/devices/intertechno.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

The PPM consists of a 220us high followed by 340us or 1400us of gap.
There is another type of remotes that have an ID prefix of 0x56 and slightly shorter timing.
"""
from ..constants import DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, OOK_PULSE_PPM
from ..output import data_make
from ..registry import device


@device(key="intertechno", name="Intertechno 433", modulation=OOK_PULSE_PPM, short_width=330, long_width=1400,
        gap_limit=1700, reset_limit=10000, disabled=1, fields=["model", "id", "slave", "master", "command"])
def intertechno_callback(decoder, bitbuffer):
    bb = bitbuffer.bb
    b = bitbuffer.bb[1]
    if bb[0][0] != 0 or (bb[1][0] != 0x56 and bb[1][0] != 0x69):
        return DECODE_ABORT_EARLY
    id_str = "%02x%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3], b[4])
    slave = b[7] & 0x0f
    master = (b[7] & 0xf0) >> 4
    command = b[6] & 0x07
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Intertechno-Remote",
        "id", "", DATA_STRING, id_str,
        "slave", "", DATA_INT, slave,
        "master", "", DATA_INT, master,
        "command", "", DATA_INT, command))
    return 1
