"""Jasco/GE Choice Alert Wireless Device Decoder.

Ported from rtl_433 src/devices/jasco.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

- Frequency: 318.01 MHz
Manchester PCM with a de-sync preamble of 0xFC0C (11111100000011000).
Packets are 32 bit, 24 bit data and 8 bit XOR checksum.
"""
from ..bitbuffer import BitBuffer
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="jasco", name="Jasco/GE Choice Alert Security Devices", modulation=OOK_PULSE_PCM, short_width=250,
        long_width=250, reset_limit=1800, fields=["model", "id", "status", "mic"])
def jasco_decode(decoder, bitbuffer):
    preamble = bytes([0xfc, 0x0c])  # length 16
    if bitbuffer.bits_per_row[0] < 80 or bitbuffer.bits_per_row[0] > 87:
        if bitbuffer.bits_per_row[0] > 0:
            decoder.logf(2, "jasco_decode", "invalid bit count %d", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_EARLY
    start_pos = bitbuffer.search(0, 0, preamble, 16) + 16
    if start_pos + 64 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH
    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(0, start_pos, packet_bits, 32)
    if packet_bits.bits_per_row[0] < 32:
        return DECODE_ABORT_LENGTH
    b = packet_bits.bb[0]
    chk = b[0] ^ b[1] ^ b[2] ^ b[3]
    if chk:
        return DECODE_FAIL_MIC
    sensor_id = (b[0] << 8) | b[1]
    s_closed = int((b[2] & 0xef) == 0xef)
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Jasco-Security",
        "id", "Id", DATA_INT, sensor_id,
        "status", "Closed", DATA_INT, s_closed,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
