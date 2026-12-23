"""Example of a generic remote using PT2260/PT2262 SC2260/SC2262 EV1527 protocol (Waveman switch).

Ported from rtl_433 src/devices/waveman.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

fixed bit width of 1445 us, short pulse is 357 us (1/4th), long pulse is 1064 (3/4th)
a packet is 15 pulses, the last pulse (short) is sync pulse, packet gap is 11.5 ms
"""
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY,
                         OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="waveman", name="Waveman Switch Transmitter", modulation=OOK_PULSE_PWM, short_width=357,
        long_width=1064, gap_limit=1400, reset_limit=12000, sync_width=0, tolerance=200,
        fields=["model", "id", "channel", "button", "state"])
def waveman_callback(decoder, bitbuffer):
    b = bitbuffer.bb[0]
    nb = [0, 0, 0]

    if bitbuffer.bits_per_row[0] != 25:
        return DECODE_ABORT_LENGTH

    if b[0] == 0xFF and b[1] == 0xFF and b[2] == 0xFF:
        return DECODE_ABORT_EARLY

    if (b[0] & 0xaa) != 0xaa or (b[1] & 0xaa) != 0xaa or (b[2] & 0xaa) != 0xaa:
        return DECODE_FAIL_SANITY

    for i in range(3):
        nb[i] = ((0x00 if (b[i] & 0x40) else 0x01)
                 | (0x00 if (b[i] & 0x10) else 0x02)
                 | (0x00 if (b[i] & 0x04) else 0x04)
                 | (0x00 if (b[i] & 0x01) else 0x08))

    if nb[2] != 0xe and nb[2] != 0x6:
        decoder.logf(2, "waveman_callback", "implausible state nibble: %x", nb[2])
        return DECODE_FAIL_SANITY

    id_str = chr(ord('A') + nb[0])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Waveman-Switch",
        "id", "", DATA_STRING, id_str,
        "channel", "", DATA_INT, (nb[1] >> 2) + 1,
        "button", "", DATA_INT, (nb[1] & 3) + 1,
        "state", "", DATA_STRING, "ON" if nb[2] == 0xe else "OFF"))
    return 1
