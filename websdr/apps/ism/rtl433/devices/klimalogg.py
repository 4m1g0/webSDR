"""Klimalogg/30.3180.IT sensor decoder (also Klimalogg/30.3181.IT without humidity).

Ported from rtl_433 src/devices/klimalogg.c (GPL-2.0-or-later), Copyright (C) 2020 Benjamin Larsson.

Information from https://github.com/baycom/tfrec. The message is 2 bytes of sync word plus 9 bytes of data,
the whole message (including sync word) is bit reflected.
    0x2d 0xd4 II II sT TT HH BB SS 0x56 CC
"""
from ..bit_util import crc8, f32, reflect_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_NRZS)
from ..output import data_make
from ..registry import device


@device(key="klimalogg", name="Klimalogg", modulation=OOK_PULSE_NRZS, short_width=26, long_width=0, gap_limit=0,
        reset_limit=1000, disabled=1,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "sequence_nr", "mic"])
def klimalogg_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xB4, 0x2B])  # 0x2d, 0xd4 bit reflected
    if bitbuffer.bits_per_row[0] < 11 * 8:
        return DECODE_ABORT_LENGTH
    bit_offset = bitbuffer.search(0, 0, preamble_pattern, 16) + 16
    if bit_offset + 9 * 8 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH
    b = bytearray(10)
    bitbuffer.extract_bytes(0, bit_offset, b, 9 * 8)
    if b[7] != 0x6a:  # 0x56 bit reflected
        return DECODE_FAIL_SANITY
    reflect_bytes(b, 9)
    crc = crc8(b, 9, 0x31, 0)
    if crc:
        return DECODE_FAIL_MIC
    id_ = (b[0] & 0x7f) << 8 | b[1]
    temp_raw = (b[2] & 0x0f) * 100 + (b[3] >> 4) * 10 + (b[3] & 0x0f)
    temperature = f32((temp_raw - 400) * f32(0.1))
    humidity = b[4] & 0x7f  # fixed 0x6a when saturated or n/a
    battery_low = (b[5] & 0x80) >> 7
    sequence_nr = (b[6] & 0xf0) >> 4
    # Set humidity error code to 100%
    if humidity == 0x6a:
        humidity = 100
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Klimalogg-Pro",
        "id", "Id", DATA_FORMAT, "%04x", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "humidity", "Humidity", DATA_INT, humidity,
        "sequence_nr", "Sequence Number", DATA_INT, sequence_nr,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
