"""Bresser Weather Center 6-in-1, 7-in-1 indoor, soil, new 5-in-1, 3-in-1 wind gauge, Froggit WH6000, Ventus C8488A.

Ported from rtl_433 src/devices/bresser_6in1.c (GPL-2.0-or-later), Copyright (C) 2019 Christian W. Zuckschwerdt <zany@triq.net>.
"""
from ..bit_util import add_bytes, f32, lfsr_digest16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

_MOISTURE_MAP = (0, 7, 13, 20, 27, 33, 40, 47, 53, 60, 67, 73, 80, 87, 93, 99)  # scale is 20/3


@device(key="bresser_6in1",
        name="Bresser Weather Center 6-in-1, 7-in-1 indoor, soil, new 5-in-1, 3-in-1 wind gauge, Froggit WH6000, "
             "Ventus C8488A",
        modulation=FSK_PULSE_PCM, short_width=124, long_width=124, reset_limit=25000,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "sensor_type", "moisture",
                "wind_max_m_s", "wind_avg_m_s", "wind_dir_deg", "rain_mm", "uvi", "startup", "flags", "mic"])
def bresser_6in1_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xaa, 0xaa, 0x2d, 0xd4])
    msg = bytearray(18)

    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < 160 or bitbuffer.bits_per_row[0] > 440:
        decoder.logf(2, "bresser_6in1_decode", "bit_per_row %u out of range", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_EARLY  # Unrecognized data

    start_pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8) + len(preamble_pattern) * 8

    if start_pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH

    length = bitbuffer.bits_per_row[0] - start_pos
    if length < len(msg) * 8:
        decoder.logf(2, "bresser_6in1_decode", "%u too short", length)
        return DECODE_ABORT_LENGTH  # message too short

    bitbuffer.extract_bytes(0, start_pos, msg, len(msg) * 8)

    decoder.log_bitrow(2, "bresser_6in1_decode", msg, len(msg) * 8, "")

    # LFSR-16 digest, generator 0x8810 init 0x5412
    chkdgst = (msg[0] << 8) | msg[1]
    digest = lfsr_digest16(msg[2:], 15, 0x8810, 0x5412)
    if chkdgst != digest:
        decoder.logf(2, "bresser_6in1_decode", "Digest check failed %04x vs %04x", chkdgst, digest)
        return DECODE_FAIL_MIC
    # Checksum, add with carry
    chksum = msg[17]
    sum_ = add_bytes(msg[2:], 16)  # msg[2] to msg[17]
    if (sum_ & 0xff) != 0xff:
        decoder.logf(2, "bresser_6in1_decode", "Checksum failed %04x vs %04x", chksum, sum_)
        return DECODE_FAIL_MIC

    id_ = (msg[2] << 24) | (msg[3] << 16) | (msg[4] << 8) | msg[5]
    s_type = msg[6] >> 4  # 1: weather station, 2: thermo/hygro sensor, 3: pool thermometer, 4: soil probe
    startup = (msg[6] >> 3) & 1  # s.a. #1214
    chan = msg[6] & 0x7
    battery = (msg[13] >> 1) & 1  # b[13] & 0x02 is battery_good, s.a. #1993

    # temperature, humidity, shared with rain counter, only if valid BCD digits
    temp_ok = msg[12] <= 0x99 and (msg[13] & 0xf0) <= 0x90
    temp_raw = (msg[12] >> 4) * 100 + (msg[12] & 0x0f) * 10 + (msg[13] >> 4)
    temp_sign = (msg[13] >> 3) & 1
    temp_c = f32(temp_raw * f32(0.1))
    if temp_sign:
        temp_c = f32((temp_raw - 1000) * f32(0.1))
    # Correction for Bresser 3-in-1 Professional Wind Gauge, PN 7002531
    if temp_c < -50.0:
        temp_c = f32(-temp_raw * f32(0.1))

    humidity = (msg[14] >> 4) * 10 + (msg[14] & 0x0f)

    # apparently ff01 or 0000 if not available, ???0 if valid inverted BCD
    uv_ok = (msg[16] & 0x0f) == 0 and (~msg[15] & 0xff) <= 0x99 and (~msg[16] & 0xf0) <= 0x90
    uv_raw = ((~msg[15] & 0xf0) >> 4) * 100 + (~msg[15] & 0x0f) * 10 + ((~msg[16] & 0xf0) >> 4)
    uvi = f32(uv_raw * f32(0.1))
    flags = msg[16] & 0x0f  # looks like some flags, not sure

    # invert 3 bytes wind speeds
    msg[7] ^= 0xff
    msg[8] ^= 0xff
    msg[9] ^= 0xff
    wind_ok = msg[7] <= 0x99 and msg[8] <= 0x99 and msg[9] <= 0x99

    gust_raw = (msg[7] >> 4) * 100 + (msg[7] & 0x0f) * 10 + (msg[8] >> 4)
    wind_gust = f32(gust_raw * f32(0.1))
    wavg_raw = (msg[9] >> 4) * 100 + (msg[9] & 0x0f) * 10 + (msg[8] & 0x0f)
    wind_avg = f32(wavg_raw * f32(0.1))
    wind_dir = ((msg[10] & 0xf0) >> 4) * 100 + (msg[10] & 0x0f) * 10 + ((msg[11] & 0xf0) >> 4)

    # rain counter, inverted 3 bytes BCD, shared with temp/hum, only if valid digits
    msg[12] ^= 0xff
    msg[13] ^= 0xff
    msg[14] ^= 0xff
    rain_ok = msg[16] & 1
    rain_raw = ((msg[12] >> 4) * 100000 + (msg[12] & 0x0f) * 10000 + (msg[13] >> 4) * 1000
                + (msg[13] & 0x0f) * 100 + (msg[14] >> 4) * 10 + (msg[14] & 0x0f))
    rain_mm = f32(rain_raw * f32(0.1))

    # the thermo/hygro sensor and the soil moisture sensor might present valid readings
    # but do not have the hardware
    if s_type == 2 or s_type == 4:
        wind_ok = False
        uv_ok = False

    moisture = -1
    if s_type == 4 and temp_ok and 1 <= humidity <= 16:
        moisture = _MOISTURE_MAP[humidity - 1]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Bresser-6in1",
        "id", "", DATA_FORMAT, "%08x", DATA_INT, id_,
        "channel", "", DATA_INT, chan,
        "battery_ok", "Battery", DATA_COND, not rain_ok, DATA_INT, battery,
        "temperature_C", "Temperature", DATA_COND, temp_ok, DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_COND, temp_ok and moisture < 0, DATA_INT, humidity,
        "sensor_type", "Sensor type", DATA_INT, s_type,
        "moisture", "Moisture", DATA_COND, moisture >= 0, DATA_FORMAT, "%d %%", DATA_INT, moisture,
        "wind_max_m_s", "Wind Gust", DATA_COND, wind_ok, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, wind_gust,
        "wind_avg_m_s", "Wind Speed", DATA_COND, wind_ok, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, wind_avg,
        "wind_dir_deg", "Direction", DATA_COND, wind_ok, DATA_INT, wind_dir,
        "rain_mm", "Rain", DATA_COND, rain_ok, DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
        "uvi", "UV Index", DATA_COND, uv_ok, DATA_FORMAT, "%.1f", DATA_DOUBLE, uvi,
        "startup", "Startup", DATA_COND, startup, DATA_INT, startup,
        "flags", "Flags", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
