"""Generic doorbell implementation for Elro DB286A devices.

Ported from rtl_433 src/devices/elro_db286a.c (GPL-2.0-or-later), Copyright (C) 2016 Fabian Zaremba.

Each device seems to have two codes, which alternate for every other button press. Example code: 37f62a6c80
"""
from ..constants import DATA_STRING, DECODE_ABORT_LENGTH, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="elro_db286a", name="Elro DB286A Doorbell", modulation=OOK_PULSE_PWM, short_width=456,
        long_width=1448, gap_limit=2000, reset_limit=8000, disabled=1, fields=["model", "id"])
def elro_db286a_callback(decoder, bitbuffer):
    # 33 bits expected, 5 minimum packet repetitions (14 expected)
    row = bitbuffer.find_repeated_row(5, 33)
    if row < 0 or bitbuffer.bits_per_row[row] != 33:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]

    # 32 bits, trailing bit is dropped
    id_str = "%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3])

    data = data_make(
        "model", "", DATA_STRING, "Elro-DB286A",
        "id", "ID", DATA_STRING, id_str,
        None)
    decoder.output_data(data)
    return 1
