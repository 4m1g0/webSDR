"""Thermor A6N 132TX temperature sensor.

Ported from rtl_433 src/devices/thermor_a6n_132tx.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

32-bit frame, repeated 11 times (require 5 identical versions): IIIICC-- TTTTTTTT TTTTTTTT CCCCCCCC.
"""
from ..bit_util import f32, parity8
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="thermor_a6n_132tx", name="Thermor A6N 132TX temperature sensor", modulation=OOK_PULSE_PPM,
        short_width=1000, long_width=2000, gap_limit=2000, reset_limit=4000,
        fields=["model", "id", "channel", "temperature_C", "mic"])
def thermor_a6n_132tx_decode(decoder, bitbuffer):
    if bitbuffer.num_rows < 5:
        return DECODE_ABORT_LENGTH

    row = bitbuffer.find_repeated_row(5, 32)
    if row < 0:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[row] != 32:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]

    temp_raw = (b[1] << 8) | b[2]
    if temp_raw > 2500:
        return DECODE_FAIL_SANITY

    # Checksum low nibble: sum of low nibbles of payload bytes (mod 16)
    lo_sum = (b[0] & 0x0f) + (b[1] & 0x0f) + (b[2] & 0x0f)
    overflow = lo_sum >> 4
    if (lo_sum & 0x0f) != (b[3] & 0x0f):
        return DECODE_FAIL_MIC

    # Checksum high nibble: ID-specific
    id_ = (b[0] >> 4) & 0x0f
    hi_sum = (b[0] >> 4) + (b[1] >> 4) + (b[2] >> 4)
    chk_hi = b[3] >> 4

    if id_ == 4:
        # ID=4: high nibble is 1 bit, upper 3 bits are 0
        if chk_hi != ((hi_sum + overflow) & 1):
            return DECODE_FAIL_MIC
    else:
        # ID=3,5: MSB = parity(b0_lo) XOR parity(b1_lo) XOR parity(b2)
        #         lower 3 bits = (2 + (hi_sum & 1)) XOR overflow
        chk_hi_msb = parity8(b[0] & 0x0f) ^ parity8(b[1] & 0x0f) ^ parity8(b[2])
        chk_hi_low = (2 + (hi_sum & 1)) ^ overflow
        if chk_hi != ((chk_hi_msb << 3) | chk_hi_low):
            return DECODE_FAIL_MIC

    channel = (b[0] >> 2) & 0x03
    temperature_c = f32(temp_raw * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Thermor-A6N132TX",
        "id", "ID", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature_c,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
