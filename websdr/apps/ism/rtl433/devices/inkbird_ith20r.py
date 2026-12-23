"""Decoder for Inkbird ITH-20R (also Inkbird IBS-P01R Pool Thermometer).

Ported from rtl_433 src/devices/inkbird_ith20r.c (GPL-2.0-or-later), Copyright (C) 2020 Dmitriy Kozyrev.

FSK-PCM, preamble aa aa aa ..., sync word 2DD4, then 19 bytes: type (0-2), flags, sensor count, sw version,
battery %, device id (8-9), temperature (10-11) and external temperature (12-13) in C*10 little endian,
humidity %*10 (14-15), CRC16 (16-17, poly 0x8005 init 0x2f61 reflected).
"""
from ..bit_util import crc16lsb, f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

INKBIRD_ITH20R_CRC_POLY = 0xA001  # reflected 0x8005
INKBIRD_ITH20R_CRC_INIT = 0x86F4  # reflected 0x2f61


@device(key="inkbird_ith20r", name="Inkbird ITH-20R temperature humidity sensor", modulation=FSK_PULSE_PCM,
        short_width=100, long_width=100, reset_limit=4000,
        fields=["model", "id", "battery_ok", "sensor_num", "temperature_C", "temperature_2_C", "humidity", "mic"])
def inkbird_ith20r_callback(decoder, bitbuffer):
    preamble_pattern = bytes([0xaa, 0xaa, 0xaa, 0x2d, 0xd4])
    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < 187:
        decoder.logf(2, "inkbird_ith20r_callback", "bit_per_row %u out of range", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_LENGTH  # Unrecognized data
    start_pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    if start_pos == bitbuffer.bits_per_row[0]:
        return DECODE_FAIL_SANITY  # Not found preamble
    start_pos += len(preamble_pattern) * 8
    length = bitbuffer.bits_per_row[0] - start_pos
    decoder.logf(2, "inkbird_ith20r_callback", "start_pos=%u len=%u", start_pos, length)
    if ((length + 7) // 8) < 19:
        decoder.logf(1, "inkbird_ith20r_callback", "%u too short", length)
        return DECODE_ABORT_LENGTH  # Message too short
    # truncate any excessive bits
    length = min(length, 19 * 8)
    msg = bytearray(20)
    bitbuffer.extract_bytes(0, start_pos, msg, length)
    crc_calculated = crc16lsb(msg, 16, INKBIRD_ITH20R_CRC_POLY, INKBIRD_ITH20R_CRC_INIT)
    crc_received = msg[17] << 8 | msg[16]
    if crc_received != crc_calculated:
        decoder.logf(1, "inkbird_ith20r_callback", "CRC check failed (0x%04X != 0x%04X)", crc_calculated, crc_received)
        return DECODE_FAIL_MIC
    sensor_num = msg[4]
    battery_ok = f32(msg[7] * f32(0.01))
    sensor_id = msg[9] << 8 | msg[8]
    temperature = f32(s16(msg[11] << 8 | msg[10]) * f32(0.1))
    temperature_ext = f32(s16(msg[13] << 8 | msg[12]) * f32(0.1))
    humidity = f32((msg[15] << 8 | msg[14]) * f32(0.1))
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Inkbird-ITH20R",
        "id", "", DATA_INT, sensor_id,
        "battery_ok", "Battery level", DATA_DOUBLE, battery_ok,
        "sensor_num", "", DATA_INT, sensor_num,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "temperature_2_C", "Temperature2", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature_ext,
        "humidity", "Humidity", DATA_FORMAT, "%.1f %%", DATA_DOUBLE, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
