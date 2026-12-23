"""Esun EN2053 two-channel BBQ thermometer.

Ported from rtl_433 src/devices/esun_en2053.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

40 bits, OOK PPM, repeated 9 times. Data layout: ``PP 11 12 22 XX`` (0xc0 preamble, two 12 bit Fahrenheit temperatures,
checksum = sum modulo 8 plus four parity flags).
"""
from ..bit_util import parity8
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="esun_en2053", name="Esun EN2053 two-channel BBQ thermometer", modulation=OOK_PULSE_PPM, short_width=1024,
        long_width=2000, gap_limit=3000, reset_limit=7500,
        fields=["model", "temperature_1_F", "temperature_2_F", "mic"])
def esun_en2053_decode(decoder, bitbuffer):
    # The device transmits 9 repeats, require at least 2 matching rows.
    row = bitbuffer.find_repeated_row(2, 40)
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] != 40:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]

    if b[0] != 0xc0:
        return DECODE_FAIL_SANITY

    chk = (b[0] + b[1] + b[2] + b[3]) & 0x07
    for i in range(4):
        chk |= (1 ^ parity8(b[i])) << (4 + i)
    if chk != b[4]:
        decoder.log_bitrow(1, "esun_en2053_decode", b, 40, "checksum fail")
        return DECODE_FAIL_MIC

    temp1_raw = (b[1] << 4) | (b[2] >> 4)
    temp2_raw = ((b[2] & 0x0f) << 8) | b[3]
    probe1_ok = temp1_raw != 0xfd6  # disconnected probe marker
    probe2_ok = temp2_raw != 0xfd6

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Esun-EN2053",
        "temperature_1_F", "Temperature 1", DATA_COND, probe1_ok, DATA_FORMAT, "%d F", DATA_INT, temp1_raw,
        "temperature_2_F", "Temperature 2", DATA_COND, probe2_ok, DATA_FORMAT, "%d F", DATA_INT, temp2_raw,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
