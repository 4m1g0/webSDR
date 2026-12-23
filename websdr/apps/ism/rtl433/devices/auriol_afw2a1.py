"""Lidl Auriol AFW 2 A1 temperature/humidity sensor (IAN 311588).

Ported from rtl_433 src/devices/auriol_afw2a1.c (GPL-2.0-or-later), Copyright (C) 2019 LiberationFrequency.

The sensor transmits 12 identical messages of 36 bits in a single package. Layout: id (8 bit), battery, tx button,
channel (2 bit), 12 bit signed temperature x10, fixed 0xa nibble, 8 bit humidity.
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_SANITY,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="auriol_afw2a1", name="Auriol AFW2A1 temperature/humidity sensor", modulation=OOK_PULSE_PPM,
        short_width=576, long_width=1536, sync_width=0,  # No sync bit used
        gap_limit=2012, reset_limit=3954,
        fields=["model", "id", "channel", "battery_ok", "button", "temperature_C", "humidity"])
def auriol_afw2a1_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(12, 36)
    if row < 0:
        return DECODE_ABORT_EARLY  # no repeated row found
    b = bitbuffer.bb[row]

    id_ = b[0]
    battery_ok = b[1] >> 7
    tx_button = (b[1] & 0x40) >> 6
    channel = (b[1] & 0x30) >> 4
    temp_raw = s16(((b[1] & 0x0f) << 12) | (b[2] << 4))  # uses sign extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))

    # 0xa is fixed. If it differs, it is a wrong device.
    if (b[3] >> 4) != 0xa:
        decoder.log(1, "auriol_afw2a1_decode", "Not an Auriol-AFW2A1 device")
        return DECODE_FAIL_SANITY

    humidity = ((b[3] & 0x0f) << 4) | (b[4] >> 4)
    if humidity > 0x64 or humidity < 0x00 or temp_c < -51.1 or temp_c > 76.7:
        decoder.log(1, "auriol_afw2a1_decode", "Auriol-AFW2A1 data error")
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Auriol-AFW2A1",
        "id", "", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel + 1,
        "battery_ok", "Battery", DATA_INT, battery_ok,
        "button", "Button", DATA_INT, tx_button,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%.0f %%", DATA_DOUBLE, float(humidity)))
    return 1
