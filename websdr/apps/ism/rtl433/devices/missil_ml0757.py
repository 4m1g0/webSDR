"""Missil ML0757 weather station with temperature, wind and rain sensor.

Ported from rtl_433 src/devices/missil_ml0757.c (GPL-2.0-or-later), Copyright (C) 2020 Marius Lindvall.

40 bit packets sent 9 times, alternating temperature and rain+wind packets; all packets begin with an empty row.
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device

MISSIL_ML0757_FLAG_RWP = 0x04  # Rain+Wind packet flag
MISSIL_ML0757_FLAG_BAT = 0x80  # Battery low flag


@device(key="missil_ml0757", name="Missil ML0757 weather station", modulation=OOK_PULSE_PPM, short_width=975,
        long_width=1950, gap_limit=2500, reset_limit=4500, tolerance=100,
        fields=["model", "id", "battery_ok", "temperature_C", "wind_avg_km_h", "rain_mm"])
def missil_ml0757_callback(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(5, 40)
    if r < 0:
        return DECODE_ABORT_EARLY

    b = bitbuffer.bb[r]

    if bitbuffer.bits_per_row[0] > 0:
        return DECODE_ABORT_EARLY  # First row must be 0-length

    if bitbuffer.bits_per_row[r] > 40:
        return DECODE_ABORT_LENGTH  # Message too long

    if (b[4] & 0x0F) != 0x0F:
        return DECODE_ABORT_EARLY  # Tail bits not 1111

    # Read fields from sensor data
    id_ = b[0]
    flags = b[1]
    f12bit = s16((b[2] << 4) | (b[3] >> 4)) & 0xFFF
    f8bit = (((b[3] & 0x0F) << 4) | (b[4] >> 4)) & 0xFF

    # Parse flags
    flag_bat = flags & MISSIL_ML0757_FLAG_BAT
    flag_rwp = flags & MISSIL_ML0757_FLAG_RWP

    # Parse temperature
    if f12bit & 0x800:  # Sign bit set; negative temperature
        temp_c = f32((0x1000 - f12bit) * f32(-0.1))
    else:
        temp_c = f32(f12bit * f32(0.1))

    # Parse rainfall
    rainfall = f32(f12bit * f32(0.45))

    # Parse wind speed
    if f8bit == 0x00:
        wind_kph = 0.0
    elif f8bit == 0x80:
        wind_kph = f32(1.4)
    elif f8bit == 0xC0:
        wind_kph = f32(2.8)
    else:
        wind_kph = f32((f8bit + 2) * f32(1.4))

    if flag_rwp:  # Rainfall and wind
        data = data_make(
            "model", "", DATA_STRING, "Missil-ML0757",
            "id", "ID", DATA_INT, id_,
            "battery_ok", "Battery", DATA_INT, int(not flag_bat),
            "rain_mm", "Total rain", DATA_FORMAT, "%.2f mm", DATA_DOUBLE, rainfall,
            "wind_avg_km_h", "Wind speed", DATA_FORMAT, "%.2f km/h", DATA_DOUBLE, wind_kph)
    else:  # Temperature
        data = data_make(
            "model", "", DATA_STRING, "Missil-ML0757",
            "id", "ID", DATA_INT, id_,
            "battery_ok", "Battery", DATA_INT, int(not flag_bat),
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c)

    decoder.output_data(data)
    return 1
