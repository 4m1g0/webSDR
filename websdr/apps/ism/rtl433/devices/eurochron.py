"""Eurochron temperature and humidity sensor.

Ported from rtl_433 src/devices/eurochron.c (GPL-2.0-or-later), Copyright (c) 2019 by Oliver Weyhmuller.

Datagram format: ``IIIIIIII B00P0000 HHHHHHHH TTTTTTTT TTTT`` (id, battery low, TX button, humidity, temperature in
0.1 C). Disabled by default (could easily trigger false alarms).
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="eurochron", name="Eurochron temperature and humidity sensor", modulation=OOK_PULSE_PPM, short_width=1016,
        long_width=2024, gap_limit=2100, reset_limit=8200, disabled=1,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "button"])
def eurochron_decode(decoder, bitbuffer):
    # Validation checks
    row = bitbuffer.find_repeated_row(3, 36)

    if row < 0:  # repeated rows?
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[row] > 36:  # 36 bits per row?
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]

    if b[1] & 0x0F:  # is lower nibble of second byte zero?
        return DECODE_FAIL_SANITY

    # Extract data
    device_id = b[0]

    temp_raw = s16((b[3] << 8) | (b[4] & 0xf0))
    temp_c = f32((temp_raw >> 4) * f32(0.1))

    humidity = b[2]
    battery_low = b[1] >> 7
    button = (b[1] & 0x10) >> 4

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Eurochron-TH",
        "id", "", DATA_INT, device_id,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_INT, humidity,
        "button", "Button", DATA_INT, button))
    return 1
