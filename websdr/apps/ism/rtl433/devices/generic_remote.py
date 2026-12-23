"""Generic Remote SC226x EV1527.

Ported from rtl_433 src/devices/generic_remote.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..constants import DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="generic_remote", name="Generic Remote SC226x EV1527", modulation=OOK_PULSE_PWM, short_width=464,
        long_width=1404, reset_limit=1800, sync_width=0, tolerance=200, fields=["model", "id", "cmd", "tristate"])
def generic_remote_callback(decoder, bitbuffer):
    b = bitbuffer.bb[0]

    # invert bits, short pulse is 0, long pulse is 1
    b[0] = ~b[0] & 0xFF
    b[1] = ~b[1] & 0xFF
    b[2] = ~b[2] & 0xFF

    bits = bitbuffer.bits_per_row[0]

    # Validate package
    if (bits != 25
            or (b[3] & 0x80) == 0  # Last bit (MSB here) is always 1
            or (b[0] == 0 and b[1] == 0)  # Reduce false positives. ID 0x0000 not supported
            or b[2] == 0):  # Reduce false positives. CMD 0x00 not supported
        return DECODE_ABORT_LENGTH

    id_16b = b[0] << 8 | b[1]
    cmd_8b = b[2]

    # output tristate coding
    full = b[0] << 16 | b[1] << 8 | b[2]
    chars = []
    for i in range(22, -1, -2):
        chars.append("0ZX1"[(full >> i) & 0x03])  # 01 = floating "open", 10 invalid for SC226x
    tristate = "".join(chars)

    data = data_make(
        "model", "", DATA_STRING, "Generic-Remote",
        "id", "House Code", DATA_INT, id_16b,
        "cmd", "Command", DATA_INT, cmd_8b,
        "tristate", "Tri-State", DATA_STRING, tristate)
    decoder.output_data(data)
    return 1
