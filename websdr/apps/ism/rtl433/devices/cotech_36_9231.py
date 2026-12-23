"""Cotech 36-9231 weather station, FT020TL outdoor sensor (LoRa SF7, 500 kHz bandwidth, 868.35 MHz).

Ported from rtl_433 src/devices/cotech_36_9231.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson <banan@ludd.ltu.se>.

The decoder is a plain port of the payload decoding. The LoRa physical layer is not implemented in this package
(``modulation=LORA`` has no slicer), so the device is registered but never fed by the pulse pipeline.

15 byte payload: D4 II FF WW GG AA xR RR xT TT HH xx xx xx CC (marker 0xd4, id, flags, wind, gust, direction, rain,
temperature, humidity, CRC-8 poly 0x31 init 0x00).
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, LORA)
from ..output import data_make
from ..registry import device


@device(key="cotech_36_9231", name="Cotech 36-9231 FT020TL LoRa weather station", modulation=LORA,
        fields=["model", "id", "battery_ok", "temperature_F", "humidity", "rain_mm", "wind_dir_deg",
                "wind_avg_m_s", "wind_max_m_s", "mic"])
def cotech_36_9231_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] != 120:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[0]
    if b[0] != 0xd4:
        return DECODE_ABORT_EARLY

    if crc8(b, 15, 0x31, 0x00):
        decoder.log(2, "cotech_36_9231_decode", "CRC8 fail")
        return DECODE_FAIL_MIC

    id_ = b[1]
    battery_low = (b[2] >> 3) & 1
    wind = ((b[2] & 1) << 8) | b[3]
    gust = (((b[2] >> 1) & 1) << 8) | b[4]
    wind_dir = (((b[2] >> 2) & 1) << 8) | b[5]
    rain = ((b[6] & 0x0f) << 8) | b[7]
    temp_raw = ((b[8] & 0x0f) << 8) | b[9]
    humidity = b[10]
    temp_f = f32((temp_raw - 400) * f32(0.1))
    rain_mm = f32(rain * f32(0.1))
    wind_avg_m_s = f32(wind * f32(0.1))
    wind_max_m_s = f32(gust * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Cotech-369231",
        "id", "ID", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp_f,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
        "wind_dir_deg", "Wind direction", DATA_INT, wind_dir,
        "wind_avg_m_s", "Wind", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, wind_avg_m_s,
        "wind_max_m_s", "Gust", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, wind_max_m_s,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
