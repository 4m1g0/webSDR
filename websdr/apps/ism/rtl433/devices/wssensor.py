"""Hyundai WS SENZOR Remote Temperature Sensor.

Ported from rtl_433 src/devices/wssensor.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device

WS_PACKETLEN = 24
WS_MINREPEATS = 4
WS_REPEATS = 23


@device(key="wssensor", name="Hyundai WS SENZOR Remote Temperature Sensor", modulation=OOK_PULSE_PPM,
        short_width=1000, long_width=2000, gap_limit=2400, reset_limit=4400,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "button"])
def wssensor_decode(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(WS_MINREPEATS, WS_REPEATS)
    if r < 0 or bitbuffer.bits_per_row[r] != WS_PACKETLEN:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[r]

    if (not b[0] and not b[1] and not b[2]) or (b[0] == 0xff and b[1] == 0xff and b[2] == 0xff):
        decoder.log(2, "wssensor_decode", "DECODE_FAIL_SANITY data all 0x00 or 0xFF")
        return DECODE_FAIL_SANITY

    temperature = s16((b[0] << 8) | (b[1] & 0xf0))  # uses sign extend
    battery_status = (b[1] & 0x08) >> 3
    startup = (b[1] & 0x04) >> 2
    channel = (b[1] & 0x03) + 1
    sensor_id = b[2]

    temperature_c = f32((temperature >> 4) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Hyundai-WS",
        "id", "House Code", DATA_INT, sensor_id,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(bool(battery_status)),
        "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temperature_c,
        "button", "Button", DATA_INT, startup))
    return 1
