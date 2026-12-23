"""Celsia CZC1 Thermostat.

Ported from rtl_433 src/devices/celsia_czc1.c (GPL-2.0-or-later), Copyright (C) 2023 Liban Hannan <liban.p@gmail.com>.

OOK_PCM, preamble {40}cccccccccccccccccccc + sync {32}55555555, each data symbol is 4 raw bits (0101 = 0, 1010 = 1),
terminated by 0xf0. Command packets have 5 data bytes, pairing packets 4 (CRC-8 poly 0x31, init 0xd7).
"""
from ..bit_util import crc8, reverse8
from ..bitbuffer import BitBuffer
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_OTHER, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="celsia_czc1", name="Celsia CZC1 Thermostat", modulation=OOK_PULSE_PCM, short_width=1220,
        long_width=1220, reset_limit=4880, tolerance=20, fields=["model", "id", "heat", "mic"])
def celsia_czc1_decode(decoder, bitbuffer):
    fn = "celsia_czc1_decode"
    preamble = bytes([0xcc, 0xcc, 0xcc, 0xcc, 0x55, 0x55, 0x55, 0x55])

    # data section in command packet == 160 bits
    # data section in pair packet == 128 bits
    # terminal 0xf == 4 bits
    if bitbuffer.num_rows > 1 or bitbuffer.bits_per_row[0] < 144:
        return DECODE_ABORT_EARLY

    preamble_end = bitbuffer.search(0, 0, preamble, 64) + 64
    first_byte = preamble_end >> 3
    if preamble_end >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY

    if preamble_end + 132 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH

    decoded_bits = BitBuffer()

    # convert raw bits to symbols
    bits = bitbuffer.bb[0]
    n_bytes = bitbuffer.bits_per_row[0] >> 3
    ipos = first_byte
    while ipos < n_bytes:
        if bits[ipos] == 0xf0:
            break
        v = bits[ipos]
        if v == 0x55:
            decoded_bits.add_bit(0)
            decoded_bits.add_bit(0)
        elif v == 0x5a:
            decoded_bits.add_bit(0)
            decoded_bits.add_bit(1)
        elif v == 0xa5:
            decoded_bits.add_bit(1)
            decoded_bits.add_bit(0)
        elif v == 0xaa:
            decoded_bits.add_bit(1)
            decoded_bits.add_bit(1)
        ipos += 1

    decoder.log_bitbuffer(2, fn, decoded_bits, "Extracted data")

    b = decoded_bits.bb[0]
    crc = crc8(b, 8, 0x31, 0xd7) & 0xFF
    if crc != 0:
        decoder.log(2, fn, "Decode failed: CRC failed")
        return DECODE_FAIL_MIC

    # Check if a 0x00 pair packet or a 0xf0 command packet
    if b[2] != 0x00 and b[2] != 0xf0:
        decoder.log(1, fn, "Unknown packet type")
        return DECODE_FAIL_OTHER

    id_ = (b[0] << 8) | b[1]
    heat_ok = b[2] == 0xf0  # is it a command packet?
    heat = reverse8(b[3])  # command packet only

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Celsia-CZC1",
        "id", "", DATA_FORMAT, "%x", DATA_INT, id_,
        "heat", "Heat", DATA_COND, heat_ok, DATA_INT, heat,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
