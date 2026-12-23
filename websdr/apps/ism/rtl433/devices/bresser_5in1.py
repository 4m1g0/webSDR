"""Bresser Weather Center 5-in-1 (FSK PCM, 868.3 MHz), also the Bresser Professional Rain Gauge.

Ported from rtl_433 src/devices/bresser_5in1.c (GPL-2.0-or-later), Copyright (C) 2018 Daniel Krueger, Copyright (C) 2019 Christian W. Zuckschwerdt <zany@triq.net>.
"""
from ..bit_util import f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="bresser_5in1", name="Bresser Weather Center 5-in-1", modulation=FSK_PULSE_PCM, short_width=124,
        long_width=124, reset_limit=25000,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "wind_max_m_s", "wind_avg_m_s",
                "wind_dir_deg", "rain_mm", "mic"])
def bresser_5in1_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xaa, 0xaa, 0xaa, 0x2d, 0xd4])
    msg = bytearray(26)

    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < 248 or bitbuffer.bits_per_row[0] > 440:
        decoder.logf(2, "bresser_5in1_decode", "bit_per_row %u out of range", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_EARLY  # Unrecognized data

    start_pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)

    if start_pos == bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH
    start_pos += len(preamble_pattern) * 8
    length = bitbuffer.bits_per_row[0] - start_pos
    if (length + 7) // 8 < len(msg):
        decoder.logf(2, "bresser_5in1_decode", "%u too short", length)
        return DECODE_ABORT_LENGTH  # message too short
    # truncate any excessive bits
    length = min(length, len(msg) * 8)

    bitbuffer.extract_bytes(0, start_pos, msg, length)

    # First 13 bytes need to match inverse of last 13 bytes
    for col in range(len(msg) // 2):
        if (msg[col] ^ msg[col + 13]) != 0xff:
            decoder.logf(2, "bresser_5in1_decode", "Parity wrong at %u", col)
            return DECODE_FAIL_MIC  # message isn't correct

    sensor_id = msg[14]

    temp_ok = (msg[20] & 0x0f) <= 9  # BCD, 0x0f on error
    temp_raw = (msg[20] & 0x0f) + ((msg[20] & 0xf0) >> 4) * 10 + (msg[21] & 0x0f) * 100
    if msg[25] & 0x0f:
        temp_raw = -temp_raw
    temperature = f32(temp_raw * f32(0.1))

    humidity_ok = (msg[22] & 0x0f) <= 9  # BCD, 0x0f on error
    humidity = (msg[22] & 0x0f) + ((msg[22] & 0xf0) >> 4) * 10

    wind_direction_deg = f32(((msg[17] & 0xf0) >> 4) * f32(22.5))

    gust_raw = ((msg[17] & 0x0f) << 8) + msg[16]  # fix merbanan/rtl_433#1315
    wind_gust = f32(gust_raw * f32(0.1))

    wind_raw = (msg[18] & 0x0f) + ((msg[18] & 0xf0) >> 4) * 10 + (msg[19] & 0x0f) * 100
    wind_avg = f32(wind_raw * f32(0.1))

    rain_raw = ((msg[23] & 0x0f) + ((msg[23] & 0xf0) >> 4) * 10 + (msg[24] & 0x0f) * 100
                + ((msg[24] & 0xf0) >> 4) * 1000)
    rain = f32(rain_raw * f32(0.1))

    battery_low = msg[25] & 0x80

    sensor_type = msg[15] & 0x7f

    # check if the message is from a Bresser Professional Rain Gauge
    if 0x39 <= sensor_type <= 0x3b:
        # rescale the rain sensor readings
        rain = f32(rain * f32(2.5))
        data = data_make(
            "model", "", DATA_STRING, "Bresser-ProRainGauge",
            "id", "", DATA_INT, sensor_id,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_C", "Temperature", DATA_COND, temp_ok, DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
            "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")
    else:
        data = data_make(
            "model", "", DATA_STRING, "Bresser-5in1",
            "id", "", DATA_INT, sensor_id,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_C", "Temperature", DATA_COND, temp_ok, DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
            "humidity", "Humidity", DATA_COND, humidity_ok, DATA_INT, humidity,
            "wind_max_m_s", "Wind Gust", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, wind_gust,
            "wind_avg_m_s", "Wind Speed", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, wind_avg,
            "wind_dir_deg", "Direction", DATA_FORMAT, "%.1f", DATA_DOUBLE, wind_direction_deg,
            "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")
    decoder.output_data(data)
    return 1
