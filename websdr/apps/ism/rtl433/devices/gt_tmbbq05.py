"""Globaltronics Quigg BBQ GT-TMBBQ-05 (BBQ thermometer sold at Aldi, Germany).

Ported from rtl_433 src/devices/gt_tmbbq05.c (GPL-2.0-or-later), Copyright (C) 2019 Olaf Glage.

One data row contains 33 bits and is repeated 8 times, each followed by a 0-row. Temperature in Fahrenheit + 90 (10 bit).
Frame structure: ``0 SSSSSSSS tttttttt ssssssss TT?Pcccc`` (static id bytes, temperature low 8 bits, upper 2 bits,
odd parity bit, sum of the first 5 nibbles).
"""
from ..bit_util import add_nibbles, f32, parity_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="gt_tmbbq05", name="Globaltronics QUIGG GT-TMBBQ-05", modulation=OOK_PULSE_PPM, short_width=2000,
        long_width=4000, gap_limit=4200, reset_limit=9100, fields=["model", "id", "temperature_F", "mic"])
def gt_tmbbq05_decode(decoder, bitbuffer):
    b = bytearray(4)

    # 33 bit, repeated multiple times (technically it is repeated 8 times, look for 5 identical versions)
    r = bitbuffer.find_repeated_row(5, 33)

    # we're looking for exactly 33 bits
    if r < 0 or bitbuffer.bits_per_row[r] != 33:
        return DECODE_ABORT_LENGTH

    # remove the first leading bit and extract the 4 bytes carrying the data
    bitbuffer.extract_bytes(r, 1, b, 32)

    # Prevent false positives from 'allzero'
    if not b[0] and not b[1] and not b[2] and not b[3]:
        decoder.log(2, "gt_tmbbq05_decode", "DECODE_FAIL_SANITY data all zero")
        return DECODE_FAIL_SANITY

    # Parity check over 7 nibbles (must be ODD)
    p = bytearray(b)
    p[3] = p[3] & 0xF0

    if parity_bytes(p, 4):
        decoder.log(2, "gt_tmbbq05_decode", "gt_tmbbq05_decode: parity check failed (should be ODD)")
        return DECODE_FAIL_MIC

    sum_ = add_nibbles(b, 3) + (b[3] >> 4)
    if (sum_ & 0xf) != (b[3] & 0xf):
        decoder.log_bitrow(2, "gt_tmbbq05_decode", b, 32, "Bad checksum (%x)" % sum_)
        return DECODE_FAIL_MIC

    # temperature: concat the upper bits to the lower bits and subtract the fixed offset 90
    tempf = (((b[3] & 0xc0) << 2) | b[1]) - 90

    # device id: concat the two bytes
    device_id = (b[0] << 8) | b[2]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "GT-TMBBQ05",
        "id", "ID Code", DATA_INT, device_id,
        "temperature_F", "Temperature", DATA_FORMAT, "%.2f F", DATA_DOUBLE, f32(tempf),
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
