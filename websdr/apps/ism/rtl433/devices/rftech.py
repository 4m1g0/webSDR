"""RF-tech decoder (INFRA 217S34).

Ported from rtl_433 src/devices/rftech.c (GPL-2.0-or-later), Copyright (C) 2016 Erik Johannessen.

Also marked INFRA 217S34, Ewig Industries Macao. 24 bits: id, integer temperature (bit 7 = sign), tenths and flags
(bit 7 fresh battery, bit 6 button press).
"""
from ..bit_util import f32
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, OOK_PULSE_PPM
from ..output import data_make
from ..registry import device


@device(key="rftech", name="RF-tech", modulation=OOK_PULSE_PPM, short_width=2000, long_width=4000, gap_limit=5000,
        reset_limit=10000, disabled=1, fields=["model", "id", "battery_ok", "temperature_C", "button"])
def rftech_callback(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(3, 24)

    if r < 0 or bitbuffer.bits_per_row[r] != 24:
        return DECODE_ABORT_LENGTH
    b = bitbuffer.bb[r]

    sensor_id = b[0]
    temp_c = f32((b[1] & 0x7f) + f32((b[2] & 0x0f) * f32(0.1)))
    if b[1] & 0x80:
        temp_c = -temp_c

    battery = int((b[2] & 0x80) == 0x80)
    button = int((b[2] & 0x60) != 0)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "RF-tech",
        "id", "Id", DATA_INT, sensor_id,
        "battery_ok", "Battery", DATA_INT, battery,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "button", "Button", DATA_INT, button))
    return 1
