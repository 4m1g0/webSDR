"""Mebus 433.

Ported from rtl_433 src/devices/mebus.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

@todo Documentation needed (as in the C source).
"""
from ..bit_util import f32, s16, s8, u16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="mebus433", name="Mebus 433", modulation=OOK_PULSE_PPM, short_width=800,  # guessed, no samples available
        long_width=1600,  # guessed, no samples available
        gap_limit=2400, reset_limit=6000,
        disabled=1,  # add docs, tests, false positive checks and then re-enable
        fields=["model", "id", "channel", "battery_ok", "unknown1", "unknown2", "temperature_C", "humidity"])
def mebus433_decode(decoder, bitbuffer):
    bb = bitbuffer.bb

    # TODO: missing packet length validation

    if bb[0][0] == 0 and bb[1][4] != 0 and (bb[1][0] & 0x60) and bb[1][3] == bb[5][3] and bb[1][4] == bb[12][4]:
        address = bb[1][0] & 0x1f

        channel = ((bb[1][1] & 0x30) >> 4) + 1
        # Always 0?
        unknown1 = (bb[1][1] & 0x40) >> 6
        battery = bb[1][1] & 0x80

        # Upper 4 bits are stored in nibble 1, lower 8 bits are stored in nibble 2
        # upper 4 bits of nibble 1 are reserved for other usages.
        temp = s16(u16(bb[1][1] << 12) | (bb[1][2] << 4))
        temp = temp >> 4
        # lower 4 bits of nibble 3 and upper 4 bits of nibble 4 contains humidity as decimal value
        hum = s8((bb[1][3] << 4) | (bb[1][4] >> 4))

        # Always 0b1111?
        unknown2 = (bb[1][3] & 0xf0) >> 4

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Mebus-433",
            "id", "Address", DATA_INT, address,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, int(not not battery),
            "unknown1", "Unknown 1", DATA_INT, unknown1,
            "unknown2", "Unknown 2", DATA_INT, unknown2,
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, f32(temp * f32(0.1)),
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, hum))
        return 1
    return DECODE_ABORT_EARLY
