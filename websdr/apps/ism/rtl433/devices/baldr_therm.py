"""Baldr E0666TH Thermo-Hygrometer (remote sensor of the BaldrTherm B0598T4H4 Solar Thermo-Hygrometer set).

Ported from rtl_433 src/devices/baldr_therm.c (GPL-2.0-or-later), Copyright (C) 2025 Samuel Holland.

The sensor sends 64 bits 8 times (PPM, same modulation as Baldr-Rain). Nibbles ``II FT TT fH H0 00 0S JJ``: 8 bit ID,
flags (battery ok, unused, channel x2), 12 bit temperature (Celsius * 10), 0xf, 8 bit humidity, 0x0000, startup flag
nibble, 8 bit ID. No CRC.
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="baldr_therm", name="Baldr E0666TH Thermo-Hygrometer", modulation=OOK_PULSE_PPM, short_width=1000,
        long_width=2000, gap_limit=3000, reset_limit=5000,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "startup"])
def baldr_therm_decode(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(8, 64)
    if r < 0:
        return DECODE_ABORT_EARLY
    b = bitbuffer.bb[r]

    # we expect 64 bits but there might be a trailing 0 bit
    if bitbuffer.bits_per_row[r] > 65:
        return DECODE_ABORT_LENGTH

    # Reduce false positives.
    if ((b[1] & 0x40) != 0x00 or (b[3] & 0xf0) != 0xf0 or (b[4] & 0x0f) != 0x00 or b[5] != 0x00
            or (b[6] & 0xf7) != 0x00):
        return DECODE_ABORT_EARLY

    id_ = (b[0] << 8) | b[7]
    battery = b[1] & 0x80
    channel = ((b[1] & 0x30) >> 4) + 1
    temp_raw = s16((b[1] << 12) | (b[2] << 4))  # sign-extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))
    humidity = ((b[3] << 4) | (b[4] >> 4)) & 0xFF
    startup = b[6] & 0x08

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Baldr-E0666TH",
        "id", "ID", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(bool(battery)),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "startup", "Startup", DATA_INT, int(bool(startup))))
    return 1
