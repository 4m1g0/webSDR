"""WS2032 weather station.

Ported from rtl_433 src/devices/ws2032.c (GPL-2.0-or-later), Copyright (C) 2019 Christian W. Zuckschwerdt
<zany@triq.net>.
"""
from ..bit_util import add_bytes, crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="ws2032", name="WS2032 weather station", modulation=OOK_PULSE_PWM, short_width=500, long_width=1000,
        gap_limit=750, reset_limit=4000,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "wind_dir_deg", "wind_avg_km_h",
                "wind_max_km_h", "rain", "flags", "mic"])
def fineoffset_ws2032_decode(decoder, bitbuffer):
    preamble = bytes([0x0a])  # 8 bits, 0xf5 inverted

    row = bitbuffer.find_repeated_row(2, 14 * 8)
    if row < 0:
        return DECODE_ABORT_EARLY

    offset = bitbuffer.search(row, 0, preamble, 8)
    if offset + 14 * 8 > bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_LENGTH

    bitbuffer.invert()
    b = bytearray(14)
    bitbuffer.extract_bytes(row, offset, b, 14 * 8)

    sum_ = add_bytes(b, 12)
    if sum_ == 0:
        return DECODE_FAIL_SANITY
    if (sum_ & 0xff) != b[12]:
        return DECODE_FAIL_MIC
    if crc8(b, 14, 0x31, 0x00):
        return DECODE_FAIL_MIC

    device_id = (b[1] << 8) | b[2]
    flags = b[3] & 0xfe
    battery_low = b[3] & 0x01
    dir_ = (b[4] >> 4) * f32(22.5)
    temp_sign = -1 if (b[4] & 0x08) else 1
    temp_raw = ((b[4] & 0x07) << 8) | b[5]
    temperature = f32(temp_sign * temp_raw * f32(0.1))
    humidity = b[6]
    speed = f32(f32(b[7] * f32(0.43)) * f32(3.6))
    gust = f32(f32(b[8] * f32(0.43)) * f32(3.6))
    rain_raw = (b[9] << 16) | (b[10] << 8) | b[11]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "WS2032",
        "id", "Station ID", DATA_FORMAT, "%04X", DATA_INT, device_id,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "wind_dir_deg", "Wind Direction", DATA_FORMAT, "%.1f", DATA_DOUBLE, dir_,
        "wind_avg_km_h", "Wind avg speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed,
        "wind_max_km_h", "Wind gust", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, gust,
        "rain", "Rain tips", DATA_INT, rain_raw,
        "flags", "Flags", DATA_FORMAT, "%02x", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
