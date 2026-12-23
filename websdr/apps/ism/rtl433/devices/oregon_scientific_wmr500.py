"""Oregon Scientific WMR500 professional All-In-One weather station.

Ported from rtl_433 src/devices/oregon_scientific_wmr500.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

FSK PCM, ~26 us bit width, levels inverted. A 40 bit preamble/sync (0x552c6e2c6e in the inverted domain) precedes each
message. LEN=14 (short, not reported) or LEN=25 (long: humidity = 208 - b[16], temperature = (b[14] - 169) * 0.7) with
CRC-16 poly 0x8005 and message specific init values.
"""
from ..bit_util import crc16, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="oregon_scientific_wmr500", name="Oregon Scientific WMR500 weather station", modulation=FSK_PULSE_PCM,
        short_width=26, long_width=26, reset_limit=312,
        fields=["model", "id", "temperature_C", "humidity", "mic"])
def oregon_scientific_wmr500_decode(decoder, bitbuffer):
    # preamble/sync, in the inverted domain (see invert() below).
    preamble_pattern = bytes([0x55, 0x2c, 0x6e, 0x2c, 0x6e])

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    bitbuffer.invert()

    row_len = bitbuffer.bits_per_row[0]
    pos = bitbuffer.search(0, 0, preamble_pattern, 40)
    if pos >= row_len:
        return DECODE_ABORT_EARLY
    pos += 40
    if pos + 8 > row_len:
        return DECODE_ABORT_LENGTH

    b = bytearray(28)
    avail_bytes = (row_len - pos) // 8
    if avail_bytes > len(b):
        avail_bytes = len(b)
    bitbuffer.extract_bytes(0, pos, b, avail_bytes * 8)

    len_ = b[0]
    if len_ == 14:
        total_bytes = 17
        crc_init = 0x4ed0
    elif len_ == 25:
        total_bytes = 28
        crc_init = 0x1a4c
    else:
        return DECODE_ABORT_EARLY
    if avail_bytes < total_bytes:
        return DECODE_ABORT_LENGTH

    crc_calc = crc16(b, total_bytes - 2, 0x8005, crc_init)
    crc_msg = (b[total_bytes - 2] << 8) | b[total_bytes - 1]
    if crc_calc != crc_msg:
        return DECODE_FAIL_MIC

    if len_ == 14:
        # Short message: no temperature/humidity payload decoded.
        return DECODE_ABORT_EARLY

    device_id = (b[8] << 8) | b[9]

    humidity = 208 - b[16]
    if humidity < 0 or humidity > 100:
        return DECODE_FAIL_SANITY
    temperature_C = f32(f32(f32(b[14]) - f32(169.0)) * f32(0.7))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Oregon-WMR500",
        "id", "", DATA_FORMAT, "%04x", DATA_INT, device_id,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature_C,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
