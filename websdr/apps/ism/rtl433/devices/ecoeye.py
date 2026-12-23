"""Decoder for Eco-Eye solar PV / grid current monitor.

Ported from rtl_433 src/devices/ecoeye.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

FSK PCM with 200 us bit width. After the aa2dd4 sync word: PV current (16 bit, centi-amps), grid current used
(16 bit, centi-amps), 8 bit byte-add checksum. No id field.
"""
from ..bit_util import add_bytes, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="ecoeye", name="Eco-Eye solar PV/grid current monitor", modulation=FSK_PULSE_PCM, short_width=200,
        long_width=200, reset_limit=8100, fields=["model", "current_used_A", "current_pv_A", "mic"])
def ecoeye_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xaa, 0x2d, 0xd4])  # 24 bits

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    start_pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    start_pos += len(preamble_pattern) * 8
    if start_pos >= bitbuffer.bits_per_row[0]:
        decoder.log(2, "ecoeye_decode", "preamble not found")
        return DECODE_ABORT_EARLY

    msg = bytearray(5)
    if start_pos + len(msg) * 8 > bitbuffer.bits_per_row[0]:
        decoder.logf(2, "ecoeye_decode", "message too short (%u)", bitbuffer.bits_per_row[0] - start_pos)
        return DECODE_ABORT_LENGTH

    bitbuffer.extract_bytes(0, start_pos, msg, len(msg) * 8)
    decoder.log_bitrow(2, "ecoeye_decode", msg, len(msg) * 8, "MSG")

    sum_ = add_bytes(msg, 4)
    if (sum_ & 0xff) != msg[4]:
        decoder.logf(2, "ecoeye_decode", "checksum fail %02x vs %02x", sum_ & 0xff, msg[4])
        return DECODE_FAIL_MIC

    pv = (msg[0] << 8) | msg[1]
    used = (msg[2] << 8) | msg[3]

    data = data_make(
        "model", "", DATA_STRING, "EcoEye",
        "current_used_A", "Used", DATA_FORMAT, "%.2f A", DATA_DOUBLE, f32(used * f32(0.01)),
        "current_pv_A", "PV", DATA_FORMAT, "%.2f A", DATA_DOUBLE, f32(pv * f32(0.01)),
        "mic", "Integrity", DATA_STRING, "CHECKSUM",
        None)
    decoder.output_data(data)
    return 1
