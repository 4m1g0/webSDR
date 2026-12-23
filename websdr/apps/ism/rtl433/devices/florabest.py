"""Florabest FB-TH-1 BBQ Thermometer (Lidl).

Ported from rtl_433 src/devices/florabest.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

30 bits, OOK PPM, repeated about 9 times. Layout ``II II TT TT``: 16 bit id, top 13 bits of the last 16 are the
temperature (``temp_F = raw13 * 0.1 - 90``), the last bit is an odd-parity bit over all 30 bits.
"""
from ..bit_util import f32
from ..bitbuffer import bitrow_get_bit
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="florabest", name="Florabest FB-TH-1 BBQ Thermometer", modulation=OOK_PULSE_PPM, short_width=2000,
        long_width=4000, gap_limit=6000, reset_limit=11000, fields=["model", "id", "temperature_F", "mic"])
def florabest_decode(decoder, bitbuffer):
    # The device transmits many repeats, accept 3 matching rows.
    row = bitbuffer.find_repeated_row(3, 30)
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] != 30:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]

    if b[0] != 0x49:
        decoder.logf(1, "florabest_decode", "unexpected first byte: 0x%02x", b[0])
        return DECODE_FAIL_SANITY

    if not b[0] and not b[1] and not b[2] and not b[3]:
        return DECODE_ABORT_EARLY  # reduce false positives on noise

    # Parity check: XOR of all 30 bits (incl. the parity bit) is always 1.
    parity = 0
    for i in range(30):
        parity ^= bitrow_get_bit(b, i)
    if parity != 1:
        decoder.log(1, "florabest_decode", "parity check failed")
        return DECODE_FAIL_MIC

    id_ = (b[0] << 8) | b[1]
    temp_raw = (b[2] << 5) | (b[3] >> 3)
    temp_f = f32(f32(temp_raw * f32(0.1)) - f32(90.0))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Florabest-FBTH1",
        "id", "Id", DATA_FORMAT, "%04x", DATA_INT, id_,
        "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp_f,
        "mic", "Integrity", DATA_STRING, "PARITY"))
    return 1
