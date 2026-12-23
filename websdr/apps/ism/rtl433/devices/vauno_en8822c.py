"""Vauno EN8822C temperature/humidity sensor (also Esun T21, Auriol AFT 77 A1).

Ported from rtl_433 src/devices/vauno_en8822c.c (GPL-2.0-or-later), Copyright (C) 2022 Jamie Barron <gumbald@gmail.com>.
"""
from ..bit_util import add_nibbles, f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="vauno_en8822c", name="Vauno EN8822C", modulation=OOK_PULSE_PPM, short_width=2000, long_width=4000,
        tolerance=500, gap_limit=5000, reset_limit=9500,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "mic"])
def vauno_en8822c_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_prefix(4, 42)
    if row < 0:
        return DECODE_ABORT_EARLY

    b = bitbuffer.bb[row]

    # checksum is addition
    chk = ((b[4] & 0x0f) << 2) | (b[5] >> 6)
    sum_ = add_nibbles(b, 4) + (b[4] >> 4)
    if sum_ == 0:
        return DECODE_ABORT_EARLY  # reject all-zeros
    if (sum_ & 0x3f) != chk:
        return DECODE_FAIL_MIC

    device_id = b[0]
    channel = ((b[1] & 0x30) >> 4) + 1
    battery_low = (b[4] & 0x10) >> 4
    temp_raw = s16(((b[1] & 0x0f) << 12) | ((b[2] & 0xff) << 4))
    temp_c = f32((temp_raw >> 4) * f32(0.1))
    humidity = b[3] >> 1

    # Sensor family is rated -40 C to +70 C at the widest, and 7-bit humidity cannot exceed 100%.
    if temp_c < -40.0 or temp_c > 70.0 or humidity > 100:
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Vauno-EN8822C",
        "id", "ID", DATA_INT, device_id,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
