"""Clipsal CMR113 cent-a-meter power meter.

Ported from rtl_433 src/devices/cmr113.c (GPL-2.0-or-later), Copyright (C) 2021 Michael Neuling <mikey@neuling.org>.

Demodulated with OOK_PULSE_PIWM_DC (every pulse is a bit), then a second stage turns 0b00 / 0b011 patterns into
no-toggle / toggle output bits (83 bits repeated twice, three 10 bit current values in A/10).
"""
from ..bit_util import reflect_bytes
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PIWM_DC)
from ..output import data_make
from ..registry import device

COMPARE_BITS = 83
COMPARE_BYTES = (COMPARE_BITS + 7) // 8


@device(key="cmr113", name="Clipsal CMR113 Cent-a-meter power meter", modulation=OOK_PULSE_PIWM_DC,
        short_width=480, long_width=976, sync_width=2028, reset_limit=2069, tolerance=200,
        fields=["model", "current_1_A", "current_2_A", "current_3_A"])
def cmr113_decode(decoder, bitbuffer):
    buf = bytearray(4)
    b1 = bytearray(COMPARE_BYTES)
    b2 = bytearray(COMPARE_BYTES)
    b = BitBuffer()
    current = [0.0] * 3

    if bitbuffer.bits_per_row[0] < 350 or bitbuffer.bits_per_row[0] > 450:
        return DECODE_ABORT_LENGTH

    bitbuffer.extract_bytes(0, 0, buf, 32)
    if buf[0] != 0xb0 or buf[1] != 0x00 or buf[2] != 0x00:
        return DECODE_ABORT_EARLY

    start = 0
    bit = 0
    b.clear()
    while (start + 3) < bitbuffer.bits_per_row[0]:
        bitbuffer.extract_bytes(0, start, buf, 3)
        if (buf[0] >> 6) == 0x00:  # top two bits are 0b00 = no toggle
            start += 2
            b.add_bit(bit)
        elif (buf[0] >> 5) == 0x03:  # top two bits are 0b011 = toggle
            start += 3
            bit = 1 - bit  # toggle
            b.add_bit(bit)
        elif start == 0:
            start += 1  # first bit doesn't decode
        else:
            # we don't have enough bits
            return DECODE_ABORT_LENGTH

    if b.bits_per_row[0] < 2 * COMPARE_BITS + 2:
        return DECODE_ABORT_LENGTH

    # Compare the repeated section to ensure data integrity
    b.extract_bytes(0, 0, b1, COMPARE_BITS)
    b.extract_bytes(0, COMPARE_BITS + 2, b2, COMPARE_BITS)
    if b1 != b2:
        return DECODE_FAIL_MIC

    # Data is all good, so extract 3 phases of current
    for i in range(3):
        b.extract_bytes(0, 36 + i * 10, buf, 10)
        reflect_bytes(buf, 2)
        current[i] = (float(buf[0]) + ((buf[1] & 0x3) << 8)) * 0.1

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Clipsal-CMR113",
        "current_1_A", "Current 1", DATA_FORMAT, "%.1f A", DATA_DOUBLE, current[0],
        "current_2_A", "Current 2", DATA_FORMAT, "%.1f A", DATA_DOUBLE, current[1],
        "current_3_A", "Current 3", DATA_FORMAT, "%.1f A", DATA_DOUBLE, current[2]))
    return 1
