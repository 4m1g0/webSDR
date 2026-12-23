"""Cotech 36-7959 Weatherstation (also SwitchDoc Labs FT020T, Sainlogic WS019T / FT0300, Ragova FT-0310, NicetyMeter 0366).

Ported from rtl_433 src/devices/cotech_36_7959.c (GPL-2.0-or-later), Copyright (C) 2020 Andreas Holmberg <andreas@burken.se>.

OOK Manchester, 112 bit message, CRC8 poly 0x31 init 0xc0. Example raw message: {112}c6880000e80000846d20fffbfb39
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="cotech_36_7959", name="Cotech 36-7959, SwitchDocLabs FT020T wireless weather station with USB",
        modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=500, long_width=0, gap_limit=1200, reset_limit=1200,
        fields=["model", "id", "battery_ok", "temperature_F", "humidity", "rain_mm", "wind_dir_deg",
                "wind_avg_m_s", "wind_max_m_s", "light_lux", "uvi", "mic"])
def cotech_36_7959_decode(decoder, bitbuffer):
    preamble = bytes([0x01, 0x40])  # 12 bits
    r = -1
    b = bytearray(14)  # 112 bits are 14 bytes

    if bitbuffer.num_rows > 2:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[0] < 112 and bitbuffer.bits_per_row[1] < 112:
        return DECODE_ABORT_EARLY

    for i in range(bitbuffer.num_rows):
        pos = bitbuffer.search(i, 0, preamble, 12)
        pos += 12
        if pos + 112 > bitbuffer.bits_per_row[i]:
            continue  # too short or not found
        r = i
        bitbuffer.extract_bytes(i, pos, b, 112)
        break

    if r < 0:
        decoder.log(2, "cotech_36_7959_decode", "Couldn't find preamble")
        return DECODE_FAIL_SANITY

    if crc8(b, 14, 0x31, 0xc0):
        decoder.log(2, "cotech_36_7959_decode", "CRC8 fail")
        return DECODE_FAIL_MIC

    # Extract data from buffer
    id_ = ((b[0] & 0x0f) << 4) | (b[1] >> 4)  # [4:8]
    batt_low = (b[1] & 0x08) >> 3  # [12:1]
    deg_msb = (b[1] & 0x04) >> 2  # [13:1]
    gust_msb = (b[1] & 0x02) >> 1  # [14:1]
    wind_msb = b[1] & 0x01  # [15:1]
    wind = (wind_msb << 8) | b[2]  # [16:8]
    gust = (gust_msb << 8) | b[3]  # [24:8]
    wind_dir = (deg_msb << 8) | b[4]  # [32:8]
    rain = ((b[5] & 0x0f) << 8) | b[6]  # [44:12]
    temp_raw = ((b[7] & 0x0f) << 8) | b[8]  # [60:12]
    humidity = b[9]  # [72:8]
    light_lux = (b[10] << 8) | b[11] | ((b[7] & 0x80) << 9)  # [56:1][80:16]
    uvi = b[12]  # [96:8]

    temp_c = f32((temp_raw - 400) * f32(0.1))

    # On models without a light sensor, the value read for UV index is out of bounds with its top bits set
    light_is_valid = uvi <= 150  # error value seems to be 0xfb, lux would be 0xfffb

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Cotech-367959",
        "id", "ID", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not batt_low),
        "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, f32(rain * f32(0.1)),
        "wind_dir_deg", "Wind direction", DATA_INT, wind_dir,
        "wind_avg_m_s", "Wind", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, f32(wind * f32(0.1)),
        "wind_max_m_s", "Gust", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, f32(gust * f32(0.1)),
        "light_lux", "Light Intensity", DATA_COND, light_is_valid, DATA_FORMAT, "%u lux", DATA_INT, light_lux,
        "uvi", "UV Index", DATA_COND, light_is_valid, DATA_FORMAT, "%.1f", DATA_DOUBLE, f32(uvi * f32(0.1)),
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
