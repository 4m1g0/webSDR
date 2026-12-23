"""iMars T240 TPMS.

Ported from rtl_433 src/devices/tpms_imars_t240.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

OOK, Manchester encoded, half-bit time ~50 us. Packet: 32-bit raw alternating preamble (0xaaaaaaaa), then 128 raw bits
Manchester decoding to 8 bytes (B0..B7); B7 repeats B0, (B0 & 0x0f) == (B1 & 0x0f), (B3 + B4) mod 256 is a fixed per-unit
checksum (0x41 or 0x3c).
"""
from ..bitbuffer import BitBuffer
from ..constants import (DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="tpms_imars_t240", name="iMars T240 TPMS", modulation=OOK_PULSE_PCM, short_width=50, long_width=50,
        reset_limit=200, fields=["model", "type", "code", "mic"])
def tpms_imars_t240_decode(decoder, bitbuffer):
    preamble_pattern = b"\xaa\xaa\xaa"

    if bitbuffer.num_rows != 1:
        decoder.logf(2, "tpms_imars_t240_decode", "Row error")
        return DECODE_ABORT_EARLY

    len_ = bitbuffer.bits_per_row[0]
    pos = bitbuffer.search(0, 0, preamble_pattern, 24)
    if pos >= len_:
        decoder.logf(2, "tpms_imars_t240_decode", "Preamble not found")
        return DECODE_ABORT_EARLY

    if len_ - pos < 160:
        decoder.logf(2, "tpms_imars_t240_decode", "Too short")
        return DECODE_ABORT_LENGTH

    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(0, pos + 32, packet_bits, 64)
    packet_bits.invert()

    if packet_bits.bits_per_row[0] < 64:
        return DECODE_FAIL_SANITY
    b = packet_bits.bb[0]

    if b[7] != b[0]:
        return DECODE_FAIL_SANITY
    if (b[0] & 0x0f) != (b[1] & 0x0f):
        return DECODE_FAIL_SANITY
    checksum = (b[3] + b[4]) & 0xff
    if checksum != 0x41 and checksum != 0x3c:
        decoder.logf(2, "tpms_imars_t240_decode", "Checksum error")
        return DECODE_FAIL_MIC

    code_str = "%02x%02x%02x%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3], b[4], b[5], b[6])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "iMars-T240",
        "type", "", DATA_STRING, "TPMS",
        "code", "", DATA_STRING, code_str,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
