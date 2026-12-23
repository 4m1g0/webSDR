"""Rubicson 48659 meat thermometer.

Ported from rtl_433 src/devices/rubicson_48659.c (GPL-2.0-or-later), Copyright (C) 2019 Benjamin Larsson.

{32} II 12 TT CC: power-on id, sign + 10 bit temperature in Fahrenheit, checksum (add 3 bytes - byte 4 gives a6).
"""
from ..bit_util import add_bytes, u8
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="rubicson_48659", name="Rubicson 48659 Thermometer", modulation=OOK_PULSE_PPM, short_width=940,
        long_width=1900, gap_limit=2000, reset_limit=4000, fields=["model", "id", "temperature_F", "mic"])
def rubicson_48659_decode(decoder, bitbuffer):
    # Compare first four bytes of rows that have 32 or 33 bits. More than 25 repeats are not uncommon
    row = bitbuffer.find_repeated_row(10, 32)
    if row < 0:
        return DECODE_ABORT_EARLY
    b = bitbuffer.bb[row]

    if bitbuffer.bits_per_row[row] > 33 or bitbuffer.bits_per_row[row] < 10:
        return DECODE_ABORT_LENGTH

    checksum = u8(add_bytes(b, 3) - b[3])
    if checksum != 0xa6:
        return DECODE_FAIL_MIC

    id_ = b[0]
    # 1 sign bit and 10 bits for the value; NB: C precedence makes this "sign ? -1 : (1 * value)"
    if (b[1] & 0x04) >> 2:
        temp_f = -1.0
    else:
        temp_f = float(((b[1] & 0x3) << 8) | b[2])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Rubicson-48659",
        "id", "Id", DATA_INT, id_,
        "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp_f,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
