"""Jansite TPMS TY-468-eu2 / KKMOON TPMS.

Ported from rtl_433 src/devices/tpms_jansite_ty468.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

Same SP372-chip-family encoding as tpms_imars_t240: OOK, Manchester encoded, ~50 us half-bit. 32-bit raw alternating preamble
(0xaaaaaaaa), then 128 raw bits Manchester decoding to 8 bytes (B0..B7).

    temperature_C = temp_offset - ((B2 + B5) mod 256)
    pressure_kPa  = (pressure_offset - ((B5 + B6) mod 256)) * 2.5

    checksum  temp_offset  pressure_offset
    0xfb      224          273
    0x64      153          201
"""
from ..bit_util import f32
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="tpms_jansite_ty468", name="Jansite TPMS TY-468-eu2 / KKMOON TPMS", modulation=OOK_PULSE_PCM,
        short_width=50, long_width=50, reset_limit=200,
        fields=["model", "type", "temperature_C", "pressure_kPa", "code", "mic"])
def tpms_jansite_ty468_decode(decoder, bitbuffer):
    preamble_pattern = b"\xaa\xaa\xaa"

    if bitbuffer.num_rows != 1:
        decoder.logf(2, "tpms_jansite_ty468_decode", "Row error")
        return DECODE_ABORT_EARLY

    len_ = bitbuffer.bits_per_row[0]
    pos = bitbuffer.search(0, 0, preamble_pattern, 24)
    if pos >= len_:
        decoder.logf(2, "tpms_jansite_ty468_decode", "Preamble not found")
        return DECODE_ABORT_EARLY

    if len_ - pos < 160:
        decoder.logf(2, "tpms_jansite_ty468_decode", "Too short")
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
    if checksum == 0xfb:
        temp_offset = 224
        pressure_offset = 273
    elif checksum == 0x64:
        temp_offset = 153
        pressure_offset = 201
    else:
        decoder.logf(2, "tpms_jansite_ty468_decode", "Checksum error")
        return DECODE_FAIL_MIC

    temperature_c = f32(float(temp_offset - ((b[2] + b[5]) & 0xff)))
    pressure_kpa = f32((pressure_offset - ((b[5] + b[6]) & 0xff)) * f32(2.5))

    code_str = "%02x%02x%02x%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3], b[4], b[5], b[6])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Jansite-TY468",
        "type", "", DATA_STRING, "TPMS",
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, temperature_c,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, pressure_kpa,
        "code", "", DATA_STRING, code_str,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
