"""Brennenstuhl RCS 2044 remote control on 433.92 MHz, likely x1527 ("RCS 2044 N Comfort Wireless Controller Set").

Ported from rtl_433 src/devices/brennenstuhl_rcs_2044.c (GPL-2.0-or-later), Copyright (C) 2015 Paul Ortyl.

Only odd bits contain information (system code, button row, button column), even bits are set to 1; only one button at
a time is accepted.
"""
from ..constants import DATA_INT, DATA_STRING, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device

_KEYS = {0x10: "A", 0x08: "B", 0x04: "C", 0x02: "D", 0x01: "E"}  # E does not exist on the remote, but is accepted


def brennenstuhl_rcs_2044_process_row(decoder, bitbuffer, row):
    b = bitbuffer.bb[row]
    length = bitbuffer.bits_per_row[row]

    # Test bit pattern for every second bit being 1
    if 25 != length or (b[0] & 0xaa) != 0xaa or (b[1] & 0xaa) != 0xaa or (b[2] & 0xaa) != 0xaa or b[3] != 0x80:
        return 0  # something is wrong, exit now

    # extract bits for system code
    system_code = ((b[0] & 0x40) >> 2 | (b[0] & 0x10) >> 1 | (b[0] & 0x04) | (b[0] & 0x01) << 1
                   | (b[1] & 0x40) >> 6)

    # extract bits for pressed key row
    control_key = ((b[1] & 0x10) | (b[1] & 0x04) << 1 | (b[1] & 0x01) << 2 | (b[2] & 0x40) >> 5
                   | (b[2] & 0x10) >> 4)

    # ONLY ONE KEY AT A TIME IS ACCEPTED.
    key = _KEYS.get(control_key)
    if key is None:
        return 0

    # extract on/off bits (first or second key column on the remote)
    on_off = (b[2] & 0x04) >> 1 | (b[2] & 0x01)
    if on_off != 0x02 and on_off != 0x01:
        return 0  # Pressing simultaneously ON and OFF key is not useful either

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Brennenstuhl-RCS2044",
        "id", "id", DATA_INT, system_code,
        "key", "key", DATA_STRING, key,
        "state", "state", DATA_STRING, "ON" if on_off == 0x02 else "OFF"))
    return 1


@device(key="brennenstuhl_rcs_2044", name="Brennenstuhl RCS 2044", modulation=OOK_PULSE_PWM, short_width=320,
        long_width=968, gap_limit=1500, reset_limit=4000, disabled=1, fields=["model", "id", "key", "state"])
def brennenstuhl_rcs_2044_callback(decoder, bitbuffer):
    counter = 0
    for row in range(bitbuffer.num_rows):
        counter += brennenstuhl_rcs_2044_process_row(decoder, bitbuffer, row)
    return counter
