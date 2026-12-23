"""Generic temperature sensor 1.

Ported from rtl_433 src/devices/generic_temperature_sensor.c (GPL-2.0-or-later), Copyright (C) 2015 Alexandre
Coffignal.

10 24 bits frames: IIIIIIII BBTTTTTT TTTTTTTT (8 bit ID, 2 bit battery?, 12 bit temperature).
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="generic_temperature_sensor", name="Generic temperature sensor 1", modulation=OOK_PULSE_PPM,
        short_width=2000, long_width=4000, gap_limit=4800, reset_limit=10000,
        fields=["model", "id", "battery_ok", "temperature_C"])
def generic_temperature_sensor_callback(decoder, bitbuffer):
    b = bitbuffer.bb[1]

    for i in range(1, 10):
        if bitbuffer.bits_per_row[i] != 24:
            # 10 24 bits frame
            return DECODE_ABORT_LENGTH

    # reduce false positives
    if (b[0] == 0 and b[1] == 0 and b[2] == 0) or (b[0] == 0xff and b[1] == 0xff and b[2] == 0xff):
        return DECODE_ABORT_EARLY

    device_ = b[0]
    battery = (b[1] & 0xC0) >> 6
    temp_raw = s16(((b[1] & 0x3f) << 10) | (b[2] << 2))
    temp_f = f32((temp_raw >> 4) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Generic-Temperature",
        "id", "Id", DATA_INT, device_,
        "battery_ok", "Battery?", DATA_INT, battery,
        "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_f))
    return 1
