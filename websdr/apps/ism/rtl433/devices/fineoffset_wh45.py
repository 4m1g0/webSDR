"""Fine Offset Electronics WH45 air quality sensor (also Ecowitt WH45 / WH0295, Froggit DP250, Ambient Weather AQIN).

Ported from rtl_433 src/devices/fineoffset_wh45.c (GPL-2.0-or-later), Copyright (C) 2022 @anthyz.

Preamble is aaaa aaaa, sync word 2dd4. Packet layout (15 bytes): ``YY II II II 0T TT HH Bp pp BP PP CC CC XX AA``.
"""
from ..bit_util import add_bytes, crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="fineoffset_wh45", name="Fine Offset Electronics WH45 air quality sensor", modulation=FSK_PULSE_PCM,
        short_width=58, long_width=58, reset_limit=2500,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "pm2_5_ug_m3", "pm10_0_ug_m3", "co2_ppm",
                "ext_power", "mic"])
def fineoffset_wh45_decode(decoder, bitbuffer):
    fn = "fineoffset_wh45_decode"
    preamble = bytes([0xaa, 0x2d, 0xd4])  # 24 bit, part of preamble and sync word
    b = bytearray(15)

    # bit counts have been observed between 187 and 222
    if bitbuffer.bits_per_row[0] < 170 or bitbuffer.bits_per_row[0] > 240:
        return DECODE_ABORT_LENGTH

    # Find a data package and extract data buffer
    bit_offset = bitbuffer.search(0, 0, preamble, 24) + 24
    if bit_offset + len(b) * 8 > bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        decoder.log_bitbuffer(2, fn, bitbuffer, "short package at %u" % bit_offset)
        return DECODE_ABORT_LENGTH

    # Extract package data
    bitbuffer.extract_bytes(0, bit_offset, b, len(b) * 8)

    if b[0] != 0x45:  # Check for family code 0x45
        return DECODE_ABORT_EARLY

    decoder.log_bitrow(1, fn, b, len(b) * 8, "")

    # Verify checksum and CRC
    crc = crc8(b, 13, 0x31, 0x00)
    chk = add_bytes(b, 14) & 0xFF
    if crc != b[13] or chk != b[14]:
        decoder.logf(1, fn, "Checksum error: %02x %02x", crc, chk)
        return DECODE_FAIL_MIC

    id_ = (b[1] << 16) | (b[2] << 8) | b[3]
    temp_raw = (b[4] & 0x7) << 8 | b[5]
    temp_c = f32((temp_raw - 400) * f32(0.1))  # range -40.0-60.0 C
    humidity = b[6]
    battery_bars = (b[7] & 0x40) >> 4 | (b[9] & 0xC0) >> 6
    # A battery bars value of 6 means the sensor is powered via USB (the Ecowitt WS View app shows 'DC')
    ext_power = 1 if battery_bars == 6 else 0
    # Battery level is indicated with 5 bars. Convert to 0 (0 bars) to 1 (5 or 6 bars)
    battery_ok = min(f32(battery_bars * f32(0.2)), f32(1.0))
    pm2_5_raw = (b[7] & 0x3f) << 8 | b[8]
    pm2_5 = f32(pm2_5_raw * f32(0.1))
    pm10_raw = (b[9] & 0x3f) << 8 | b[10]
    pm10 = f32(pm10_raw * f32(0.1))
    co2 = (b[11] << 8) | b[12]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Fineoffset-WH45",
        "id", "ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "battery_ok", "Battery level", DATA_FORMAT, "%.1f", DATA_DOUBLE, battery_ok,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "pm2_5_ug_m3", "2.5um Fine Particulate Matter", DATA_FORMAT, "%.1f ug/m3", DATA_DOUBLE, pm2_5,
        "pm10_ug_m3", "10um Coarse Particulate Matter", DATA_FORMAT, "%.1f ug/m3", DATA_DOUBLE, pm10,
        "co2_ppm", "Carbon Dioxide", DATA_FORMAT, "%d ppm", DATA_INT, co2,
        "ext_power", "External Power", DATA_INT, ext_power,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
