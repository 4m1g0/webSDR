"""Gasmate BA1008 meat thermometer.

Ported from rtl_433 src/devices/gasmate_ba1008.c (GPL-2.0-or-later), Copyright (C) 2023 Christian W. Zuckschwerdt
<zany@triq.net>, based on protocol analysis by Lucy Winters.

Notably this protocol does not feature ID or CHANNEL information. Data layout: ``PF TT ?? ?A`` (type 0xf, sign + 2 BCD
digits temperature, checksum = nibble-wide add with carry).

Raw data: F4040BFB [-04C], F4060BF9 [-06C], F4100BEF [-10C], f0030ffc [+03C], F0230FDC [+23C], F0310FCE [+31C]
"""
from ..bit_util import add_nibbles
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="gasmate_ba1008", name="Gasmate BA1008 meat thermometer", modulation=OOK_PULSE_PPM, short_width=536,
        long_width=1668, reset_limit=2000, fields=["model", "temperature_C", "unknown_1", "mic"])
def gasmate_ba1008_decode(decoder, bitbuffer):
    fn = "gasmate_ba1008_decode"
    if bitbuffer.num_rows != 1:
        decoder.log(2, fn, "Row check fail")
        return DECODE_ABORT_LENGTH

    row = 0
    b = bitbuffer.bb[row]
    # we expect 32 bits
    if bitbuffer.bits_per_row[row] != 32:
        decoder.log(2, fn, "Length check fail")
        return DECODE_ABORT_LENGTH

    # preamble/model/type and first flag bit check
    if (b[0] & 0xf8) != 0xf0:
        decoder.log(2, fn, "Model check fail")
        return DECODE_ABORT_EARLY

    # check checksum
    if (add_nibbles(b, 4) & 0x0f) != 0x0c:
        decoder.log(2, fn, "Checksum fail")
        return DECODE_FAIL_MIC

    sign = (b[0] & 0x04) >> 2
    huns = b[0] & 0x03
    tens = (b[1] & 0xf0) >> 4
    ones = b[1] & 0x0f
    temp_raw = huns * 100 + tens * 10 + ones
    temp_c = -temp_raw if sign else temp_raw
    unknown1 = (b[2] << 4) | (b[3] >> 4)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Gasmate-BA1008",
        "temperature_C", "Temperature_C", DATA_FORMAT, "%d C", DATA_INT, temp_c,
        "unknown_1", "Unknown Value", DATA_FORMAT, "%03x", DATA_INT, unknown1,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
