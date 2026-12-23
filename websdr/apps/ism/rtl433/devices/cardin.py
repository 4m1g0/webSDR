"""Cardin S466-TX2 generic garage door remote control on 27.195 MHz.

Ported from rtl_433 src/devices/cardin.c (GPL-2.0-or-later), Copyright (C) 2018 Christian W. Zuckschwerdt <zany@triq.net>,
original implementation 2015 Denis Bodor.

Similar to an EV1527 / SC2260, with a 6152 us sync pulse then 24 bit PWM. Decodes to 9 tri-state DIP-switches and
a 2-bit button.
"""
from ..constants import DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="cardin", name="Cardin S466-TX2", modulation=OOK_PULSE_PWM, short_width=730, long_width=1400,
        sync_width=6150, gap_limit=1600, reset_limit=32000, fields=["model", "dipswitch", "rbutton"])
def cardin_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] != 24:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[0]

    # validate message as best as we can
    # constrain b[2] & 0x3f (the button) to 0x03, 0x06, 0x09, 0x0c
    if (b[2] & 0x3f) not in (0x03, 0x09, 0x0c, 0x06):
        return DECODE_ABORT_EARLY

    # Disallow the fourth tri-state option on the 9 DIP switches
    if (((b[0] & 8) == 0 and (b[1] & 8) != 0)
            or ((b[0] & 16) == 0 and (b[1] & 16) != 0)
            or ((b[0] & 32) == 0 and (b[1] & 32) != 0)
            or ((b[0] & 64) == 0 and (b[1] & 64) != 0)
            or ((b[0] & 128) == 0 and (b[1] & 128) != 0)
            or ((b[2] & 128) == 0 and (b[2] & 64) != 0)
            or ((b[0] & 1) == 0 and (b[1] & 1) != 0)
            or ((b[0] & 2) == 0 and (b[1] & 2) != 0)
            or ((b[0] & 4) == 0 and (b[1] & 4) != 0)):
        return DECODE_ABORT_EARLY

    # Get button code
    rbutton = ("11R", "10R", "01R", "00L?")
    button = rbutton[((b[2] & 0x0f) // 3) - 1]

    # Get DIP tri-state switches
    dip = ["-"] * 9
    # (dip index, mask byte 0, mask byte 1) with the same bit tests as the C code
    for idx, mask in enumerate((8, 16, 32, 64, 128)):
        if b[0] & mask:
            dip[idx] = "o"
            if b[1] & mask:
                dip[idx] = "+"
    # Dip 6
    if b[2] & 128:
        dip[5] = "o"
        if b[2] & 64:
            dip[5] = "+"
    for idx, mask in ((6, 1), (7, 2), (8, 4)):
        if b[0] & mask:
            dip[idx] = "o"
            if b[1] & mask:
                dip[idx] = "+"

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Cardin-S466",
        "dipswitch", "dipswitch", DATA_STRING, "".join(dip),
        "rbutton", "right button switches", DATA_STRING, button))
    return 1
