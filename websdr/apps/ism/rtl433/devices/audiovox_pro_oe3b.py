"""Audiovox - PRO-OE3B / PRO-OE4B Car Remote (FCC ID BGAOE3B), fixed code on 302.9 MHz.

Ported from rtl_433 src/devices/audiovox_pro_oe3b.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

Bits are inverted. Data layout ``IIII 110b1b1b 1111``: 16 bit ID, 3 bit flags indicating the button(s) pressed.
"""
from ..constants import (DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_BUTTON_STRINGS = ("Lock", "Unlock", "Option", "Trunk")


@device(key="audiovox_pro_oe3b", name="Audiovox PRO-OE3B Car Remote (-f 303.4M)", modulation=OOK_PULSE_PWM,
        short_width=445, long_width=895, reset_limit=1790, gap_limit=1790, sync_width=1368, priority=10,
        fields=["model", "id", "button_str"])
def audiovox_pro_oe3b_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] != 25:
        return DECODE_ABORT_LENGTH
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    b = bitbuffer.bb[0]

    if (b[2] & 0xaa) or b[2] == 0x55:
        return DECODE_FAIL_SANITY

    bitbuffer.invert()

    id_ = (b[0] << 8) | b[1]
    if id_ == 0 or id_ == 0xffff:
        return DECODE_FAIL_SANITY
    id_str = "%04X" % id_

    # parse buttons
    names = []
    mask = 0x01
    for i in range(4):
        if b[2] & mask:
            names.append(_BUTTON_STRINGS[i])
        mask <<= 2
    if not names:
        return DECODE_FAIL_SANITY
    button_str = "; ".join(names)

    decoder.output_data(data_make(
        "model", "model", DATA_STRING, "Audiovox-PROOE3B",
        "id", "ID", DATA_STRING, id_str,
        "button_str", "Button", DATA_STRING, button_str))
    return 1
