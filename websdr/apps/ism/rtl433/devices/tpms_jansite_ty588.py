"""Jansite TPMS TY588-EU2.

Ported from rtl_433 src/devices/tpms_jansite_ty588.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

174 bit FSK PCM packet: 44 raw (pre-Manchester) preamble bits (99aa5a6a9aa), 128 Manchester bits -> 8 decoded bytes B0..B7,
2 padding bits. B7 repeats B0, B3 = (B0 - 0x1e) mod 256, B4 = (0x4e - B0) mod 256, (B0 & 0x0f) == (B1 & 0x0f),
temperature_C = (B2 + B5) mod 256 - 139, pressure_kPa = ((B5 + B6) mod 256 - 90) * 2.5.
"""
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def tpms_jansite_ty588_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()

    # Preamble is 44 raw bits ("99aa5a6a9aa"); Manchester data follows.
    # Decode 64 output bits: 7 data bytes (B0-B6) + 1 tail byte (B7 = B0).
    bitbuffer.manchester_decode(row, bitpos + 44, packet_bits, 64)
    if packet_bits.bits_per_row[0] < 64:
        return DECODE_ABORT_LENGTH

    b = packet_bits.bb[0]

    # Tail byte must equal B0; this is the only integrity check available.
    if b[7] != b[0]:
        return DECODE_FAIL_MIC

    # Structural checks that always hold for this encoding.
    if ((b[3] + b[4]) & 0xff) != 0x30 or (b[0] & 0x0f) != (b[1] & 0x0f):
        return DECODE_FAIL_SANITY

    raw_temp = (b[2] + b[5]) & 0xff
    raw_pressure = (b[5] + b[6]) & 0xff
    temperature = raw_temp - 139
    pressure_raw = raw_pressure - 90

    if pressure_raw < 0 or temperature < -40 or temperature > 120:
        return DECODE_FAIL_SANITY

    code_str = "%02x%02x%02x%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3], b[4], b[5], b[6])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Jansite-TY588",
        "type", "", DATA_STRING, "TPMS",
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, pressure_raw * 2.5,
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temperature),
        "code", "", DATA_STRING, code_str,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


@device(key="tpms_jansite_ty588", name="Jansite TPMS TY588-EU2", modulation=FSK_PULSE_PCM, short_width=51,
        long_width=51, reset_limit=5000, fields=["model", "type", "pressure_kPa", "temperature_C", "code", "mic"])
def tpms_jansite_ty588_callback(decoder, bitbuffer):
    # Preamble: 44 raw bits = "99aa5a6a9aa"; search by the first 24 bits.
    preamble_pattern = b"\x99\xaa\x5a"

    ret = 0
    events = 0

    # Need preamble (44 bits) + Manchester data (128 bits) = 172 bits from bitpos.
    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 24)
        if bitpos + 172 > bitbuffer.bits_per_row[0]:
            break
        ret = tpms_jansite_ty588_decode(decoder, bitbuffer, 0, bitpos)
        if ret > 0:
            events += ret
        bitpos += 2

    return events if events > 0 else ret
