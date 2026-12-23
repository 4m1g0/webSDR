"""Telldus weather station FT0385R sensors.

Ported from rtl_433 src/devices/telldus_ft0385r.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="telldus_ft0385r", name="Telldus weather station FT0385R sensors",
        modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=500, long_width=0, gap_limit=1200, reset_limit=2400,
        fields=["model", "battery_ok", "temperature_F", "humidity", "temperature_2_F", "humidity_2", "pressure_hPa",
                "rain_rate_mm_h", "rain_mm", "wind_dir_deg", "wind_avg_m_s", "wind_max_m_s", "mic"])
def telldus_ft0385r_decode(decoder, bitbuffer):
    preamble = bytes([0x14, 0xe0])  # 9 bits

    r = -1
    b = bytearray(37)  # 296 bits, 37 bytes

    if bitbuffer.num_rows > 2:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[0] < 296 and bitbuffer.bits_per_row[1] < 296:
        return DECODE_ABORT_EARLY

    for i in range(bitbuffer.num_rows):
        pos = bitbuffer.search(i, 0, preamble, 9)
        pos += 8

        if pos + 296 > bitbuffer.bits_per_row[i]:
            continue  # too short or not found

        r = i
        bitbuffer.extract_bytes(i, pos, b, 296)
        break

    if r < 0:
        decoder.log(2, "telldus_ft0385r_decode", "Couldn't find preamble")
        return DECODE_FAIL_SANITY

    if crc8(b, 37, 0x31, 0xc0):
        decoder.log(2, "telldus_ft0385r_decode", "CRC8 fail")
        return DECODE_FAIL_MIC

    deg_msb = (b[2] & 0x04) >> 2
    gust_msb = (b[2] & 0x02) >> 1
    wind_msb = b[2] & 0x01
    wind = (wind_msb << 8) | b[3]
    gust = (gust_msb << 8) | b[4]
    wind_dir = (deg_msb << 8) | b[5]
    rain_tot = (b[20] << 8) | b[21]
    temp2_msb = (b[24] & 0xf0) >> 4
    temp_raw = ((b[24] & 0x0f) << 8) | b[25]
    humidity = b[26]
    temp2_raw = (temp2_msb << 8) | b[27]
    humidity2 = b[28]
    pressure = (b[29] << 8) | b[30]

    f01 = f32(0.1)
    temp_f = f32((temp_raw - 400) * f01)
    temp2_f = f32((temp2_raw - 400) * f01)

    if temp_raw != 0x7fb:
        data = data_make(
            "model", "", DATA_STRING, "Telldus-FT0385R",
            "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp_f,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "temperature_2_F", "Temperature in", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp2_f,
            "humidity_2", "Humidity in", DATA_FORMAT, "%u %%", DATA_INT, humidity2,
            "pressure_hPa", "Pressure", DATA_FORMAT, "%.1f hPa", DATA_DOUBLE, f32(pressure * f01),
            "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, f32(rain_tot * f01),
            "wind_dir_deg", "Wind direction", DATA_INT, wind_dir,
            "wind_avg_m_s", "Wind", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, f32(wind * f01),
            "wind_max_m_s", "Gust", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, f32(gust * f01),
            "mic", "Integrity", DATA_STRING, "CRC")
    else:
        # No outdoor data
        data = data_make(
            "model", "", DATA_STRING, "Telldus-FT0385R",
            "temperature_2_F", "Temperature in", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp2_f,
            "humidity_2", "Humidity in", DATA_FORMAT, "%u %%", DATA_INT, humidity2,
            "pressure_hPa", "Pressure", DATA_FORMAT, "%.1f hPa", DATA_DOUBLE, f32(pressure * f01),
            "mic", "Integrity", DATA_STRING, "CRC")

    decoder.output_data(data)
    return 1
