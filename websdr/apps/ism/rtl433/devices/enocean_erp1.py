"""EnOcean Radio Protocol 1 (ERP1).

Ported from rtl_433 src/devices/enocean_erp1.c (GPL-2.0-or-later), Copyright (C) 2021 Christoph M. Wintersteiger.

868.3 MHz ASK, 125 kbps, inverted, 8/12 coding. Spec: https://www.enocean.com/erp1/
"""
from ..bit_util import crc8
from ..bitbuffer import BitBuffer, bitrow_get_bit, bitrow_get_byte, bitrow_hex
from ..constants import (DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def decode_8of12(b, pos, end, out):
    if pos + 12 > end:
        return DECODE_ABORT_LENGTH

    out.add_bit(bitrow_get_bit(b, pos + 0))
    out.add_bit(bitrow_get_bit(b, pos + 1))
    b2 = bitrow_get_bit(b, pos + 2)
    out.add_bit(b2)

    if b2 != int(not bitrow_get_bit(b, pos + 3)):
        return DECODE_FAIL_SANITY

    out.add_bit(bitrow_get_bit(b, pos + 4))
    out.add_bit(bitrow_get_bit(b, pos + 5))
    b6 = bitrow_get_bit(b, pos + 6)
    out.add_bit(b6)

    if b6 != int(not bitrow_get_bit(b, pos + 7)):
        return DECODE_FAIL_SANITY

    out.add_bit(bitrow_get_bit(b, pos + 8))
    out.add_bit(bitrow_get_bit(b, pos + 9))

    return (bitrow_get_bit(b, pos + 10) << 1) | bitrow_get_bit(b, pos + 11)


@device(key="enocean_erp1", name="EnOcean ERP1", modulation=OOK_PULSE_PCM, short_width=8, long_width=8, sync_width=0,
        tolerance=1, reset_limit=800, disabled=1,  # default disabled because a high sample rate is needed
        fields=["model", "telegram", "mic"])
def enocean_erp1_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    bitbuffer.invert()

    preamble = bytes([0x55, 0x20])
    start = bitbuffer.search(0, 0, preamble, 11)
    if start >= bitbuffer.bits_per_row[0]:
        return DECODE_FAIL_SANITY

    pos = start + 11
    length = bitbuffer.bits_per_row[0] - start
    end = start + length

    out = BitBuffer()
    more = 0x01
    while True:
        more = decode_8of12(bitbuffer.bb[0], pos, end, out) & 0xFF  # uint8_t
        pos += 12
        if not (pos < end and more == 0x01):
            break

    if out.bits_per_row[0] < 16:
        return DECODE_ABORT_LENGTH

    chk = crc8(out.bb[0], (out.bits_per_row[0] - 1) // 8, 0x07, 0x00)
    if chk != bitrow_get_byte(out.bb[0], out.bits_per_row[0] - 8):
        return DECODE_FAIL_MIC

    tstr = bitrow_hex(out.bb[0], out.bits_per_row[0])[:255]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "EnOcean-ERP1",
        "telegram", "", DATA_STRING, tstr,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
