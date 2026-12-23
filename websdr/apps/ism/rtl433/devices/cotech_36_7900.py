"""Cotech 36-7900 rain gauge (disabled by default: no computed checksum, only a reserved-bits plausibility check).

Ported from rtl_433 src/devices/cotech_36_7900.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

OOK PPM, the same 60 bit row repeated ~13 times: MMMMMMMMMMMMMMMM TTTTTTTTTTTT 000000000000000000000000 RRRRRRRRRRRR
(16 bit marker 0xab80, 12 bit signed temperature x10, 24 zero bits, 12 bit rain counter).
"""
from ..bit_util import f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="cotech_36_7900", name="Cotech 36-7900 rain gauge", modulation=OOK_PULSE_PPM, short_width=1000,
        long_width=2000, gap_limit=3500, reset_limit=4500, disabled=1,
        fields=["model", "id", "temperature_C", "rain_raw"])
def cotech_36_7900_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(8, 60)
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] != 60:
        return DECODE_ABORT_LENGTH

    b = bytearray(8)
    bitbuffer.extract_bytes(row, 0, b, 60)

    if b[0] != 0xab or (b[1] >> 4) != 0x8:
        return DECODE_ABORT_EARLY

    if b[3] != 0x00 or b[4] != 0x00 or b[5] != 0x00:
        return DECODE_FAIL_MIC

    id_ = (b[0] << 8) | b[1]
    temp_raw = ((b[1] & 0x0f) << 8) | b[2]
    if temp_raw & 0x800:
        temp_raw -= 0x1000
    temperature_c = f32(temp_raw * f32(0.1))
    rain_raw = (b[6] << 4) | (b[7] >> 4)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Cotech-367900",
        "id", "ID", DATA_FORMAT, "%04x", DATA_INT, id_,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature_c,
        "rain_raw", "Rain", DATA_INT, rain_raw))
    return 1
