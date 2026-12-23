"""Fine Offset Electronics WS80 weather station (also sold by EcoWitt, used with the GW1000).

Ported from rtl_433 src/devices/fineoffset_ws80.c (GPL-2.0-or-later), Copyright (C) 2022 Christian W. Zuckschwerdt
<zany@triq.net>, protocol description by @davidefa.

Preamble is aaaa aaaa aaaa, sync word is 2dd4. Packet layout:

    YY II II II LL LL BB FF TT HH WW DD GG VV UU UU AA XX
"""
from ..bit_util import add_bytes, crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="fineoffset_ws80", name="Fine Offset Electronics WS80 weather station", modulation=FSK_PULSE_PCM,
        short_width=58, long_width=58, reset_limit=1500,
        fields=["model", "id", "battery_ok", "battery_mV", "temperature_C", "humidity", "wind_dir_deg", "wind_avg_m_s",
                "wind_max_m_s", "uvi", "light_lux", "flags", "unknown", "mic"])
def fineoffset_ws80_decode(decoder, bitbuffer):
    fn = "fineoffset_ws80_decode"
    preamble = bytes([0xaa, 0x2d, 0xd4])  # 24 bit, part of preamble and sync word
    b = bytearray(18)

    # Validate package, WS80 nominal size is 219 bit periods
    if bitbuffer.bits_per_row[0] < 168 or bitbuffer.bits_per_row[0] > 240:
        return DECODE_ABORT_LENGTH

    # Find a data package and extract data buffer
    bit_offset = bitbuffer.search(0, 0, preamble, 24) + 24
    if bit_offset + len(b) * 8 > bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        decoder.log_bitbuffer(2, fn, bitbuffer, "short package at %u" % bit_offset)
        return DECODE_ABORT_LENGTH

    # Extract package data
    bitbuffer.extract_bytes(0, bit_offset, b, len(b) * 8)

    if b[0] != 0x80:  # Check for family code 0x80
        return DECODE_ABORT_EARLY

    # Verify checksum and CRC
    crc = crc8(b, 17, 0x31, 0x00)
    chk = add_bytes(b, 17) & 0xFF
    if crc != 0 or chk != b[17]:
        decoder.logf(1, fn, "Checksum error: %02x %02x", crc, chk)
        return DECODE_FAIL_MIC

    id_ = (b[1] << 16) | (b[2] << 8) | b[3]
    light_raw = (b[4] << 8) | b[5]
    light_lux = f32(light_raw * 10)  # Lux
    battery_mv = b[6] * 20  # mV
    battery_lvl = 0 if battery_mv < 1400 else (battery_mv - 1400) // 16  # 1.4V-3.0V is 0-100
    flags = b[7]  # to find the wind msb
    temp_raw = ((b[7] & 0x03) << 8) | b[8]
    temp_c = f32((temp_raw - 400) * f32(0.1))
    humidity = b[9]
    wind_avg = ((b[7] & 0x10) << 4) | b[10]
    wind_dir = ((b[7] & 0x20) << 3) | b[11]
    wind_max = ((b[7] & 0x40) << 2) | b[12]
    uv_index = b[13]
    unknown = (b[14] << 8) | b[15]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Fineoffset-WS80",
        "id", "ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "battery_ok", "Battery level", DATA_DOUBLE, f32(battery_lvl * f32(0.01)),
        "battery_mV", "Battery Voltage", DATA_FORMAT, "%d mV", DATA_INT, battery_mv,
        "temperature_C", "Temperature", DATA_COND, temp_raw != 0x3ff, DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_COND, humidity != 0xff, DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "wind_dir_deg", "Wind direction", DATA_COND, wind_dir != 0x1ff, DATA_INT, wind_dir,
        "wind_avg_m_s", "Wind speed", DATA_COND, wind_avg != 0x1ff, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE,
        f32(wind_avg * f32(0.1)),
        "wind_max_m_s", "Gust speed", DATA_COND, wind_max != 0x1ff, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE,
        f32(wind_max * f32(0.1)),
        "uvi", "UV Index", DATA_COND, uv_index != 0xff, DATA_FORMAT, "%.1f", DATA_DOUBLE, f32(uv_index * f32(0.1)),
        "light_lux", "Light", DATA_COND, light_raw != 0xffff, DATA_FORMAT, "%.1f lux", DATA_DOUBLE, light_lux,
        "flags", "Flags", DATA_FORMAT, "%02x", DATA_INT, flags,
        "unknown", "Unknown", DATA_COND, unknown != 0x3fff, DATA_INT, unknown,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
