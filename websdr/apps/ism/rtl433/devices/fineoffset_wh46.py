"""Fine Offset Electronics WH46 air quality sensor (also Ecowitt WH46).

Ported from rtl_433 src/devices/fineoffset_wh46.c (GPL-2.0-or-later), Copyright (C) 2024 @joanma747, based on
fineoffset_wh45 from @anthyz.

Preamble is aaaa aaaa, sync word 2dd4. 21 byte packet:
``YY II II II 0T TT HH Bp pp BP PP CC CC qq qq QQ QQ ?? ?? XX AA``.
"""
from ..bit_util import add_bytes, crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="fineoffset_wh46", name="Fine Offset Electronics WH46 air quality sensor", modulation=FSK_PULSE_PCM,
        short_width=58, long_width=58, reset_limit=2500,
        fields=["model", "id", "battery_ok", "battery_pct", "temperature_C", "humidity", "pm1_ug_m3", "pm2_5_ug_m3",
                "pm4_ug_m3", "pm10_ug_m3", "co2_ppm", "unknown", "ext_power", "mic"])
def fineoffset_wh46_decode(decoder, bitbuffer):
    fn = "fineoffset_wh46_decode"
    preamble = bytes([0xaa, 0x2d, 0xd4])  # 24 bit, part of preamble and sync word

    # Find a data package and extract data buffer
    bit_offset = bitbuffer.search(0, 0, preamble, len(preamble) * 8) + len(preamble) * 8
    b = bytearray(21)
    if bit_offset + len(b) * 8 > bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        decoder.log_bitbuffer(2, fn, bitbuffer, "short package at %u" % bit_offset)
        return DECODE_ABORT_LENGTH

    # Extract package data
    bitbuffer.extract_bytes(0, bit_offset, b, len(b) * 8)

    if b[0] != 0x46:  # Check for family code 0x46
        decoder.logf(1, fn, "Not our device type: %02x", b[0])
        return DECODE_ABORT_EARLY

    decoder.log_bitrow(2, fn, b, len(b) * 8, "Payload data")

    # Verify checksum and CRC
    crc = crc8(b, 19, 0x31, 0x00)
    sum_ = add_bytes(b, 20) & 0xFF
    if crc != b[19] or sum_ != b[20]:
        decoder.logf(1, fn, "Checksum error: %02x %02x", crc, sum_)
        return DECODE_FAIL_MIC

    id_ = (b[1] << 16) | (b[2] << 8) | b[3]
    temp_raw = (b[4] & 0x7) << 8 | b[5]
    temp_c = f32((temp_raw - 400) * f32(0.1))  # range -40.0-60.0 C
    humidity = b[6]
    battery_bars = (b[7] & 0x40) >> 4 | (b[9] & 0xC0) >> 6
    # A battery bars value of 6 means the sensor is powered via USB (the Ecowitt WS View app shows 'DC')
    ext_power = int(battery_bars == 6)
    batt_lvl = min(battery_bars * 20, 100)  # cap for external power
    pm2_5_raw = (b[7] & 0x3f) << 8 | b[8]
    pm2_5 = f32(pm2_5_raw * f32(0.1))
    pm10_raw = (b[9] & 0x3f) << 8 | b[10]
    pm10 = f32(pm10_raw * f32(0.1))
    co2 = (b[11] << 8) | b[12]
    pm1_raw = (b[13] << 8) | b[14]
    pm1 = f32(pm1_raw * f32(0.1))
    pm4_raw = (b[15] << 8) | b[16]
    pm4 = f32(pm4_raw * f32(0.1))
    unknown = (b[17] << 8) | b[18]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Fineoffset-WH46",
        "id", "ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(battery_bars > 1),  # Level 1 means "Low"
        "battery_pct", "Battery level", DATA_INT, batt_lvl,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "pm1_ug_m3", "1um Fine PM", DATA_FORMAT, "%.1f ug/m3", DATA_DOUBLE, pm1,
        "pm2_5_ug_m3", "2.5um Fine PM", DATA_FORMAT, "%.1f ug/m3", DATA_DOUBLE, pm2_5,
        "pm4_ug_m3", "4um Coarse PM", DATA_FORMAT, "%.1f ug/m3", DATA_DOUBLE, pm4,
        "pm10_ug_m3", "10um Coarse PM", DATA_FORMAT, "%.1f ug/m3", DATA_DOUBLE, pm10,
        "co2_ppm", "Carbon Dioxide", DATA_FORMAT, "%d ppm", DATA_INT, co2,
        "unknown", "Do not know", DATA_FORMAT, "%d ?", DATA_INT, unknown,
        "ext_power", "External Power", DATA_INT, ext_power,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
