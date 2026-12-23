"""Kia Rio UB III (UB) 2011-2017 TPMS sensor and some Hyundai models too.

Ported from rtl_433 src/devices/tpms_kia.c (GPL-2.0-or-later), Copyright (C) 2022 Lasse Mikkel Reinhold, Todor Uzunov aka teou,
TTiges, 2019 Andreas Spiess, 2017 Christian W. Zuckschwerdt <zany@triq.net>.

154 bits in a packet. Bit layout (leftmost bit in a field is the most significant):

    zzzzzzzzzzzzzzzz aaaa pppppppp tttttttt iiiiiiiiiiiiiiiiiiiiiiiiiiiiiiii dddddddd ccccc

z: 16-bit preamble = 0xed71 (omitted from Manchester decoding), a: unknown, p: pressure as PSI * 5,
t: temperature as Celsius + 50, i: 32-bit Sensor ID, d: unknown, c: first 5 bits of CRC (poly=0x07, init=0x76).
"""
from ..bit_util import crc8, f32
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def tpms_kia_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    preamble_length = 16

    start_pos = bitbuffer.manchester_decode(row, bitpos, packet_bits, 154 - preamble_length)
    if start_pos - bitpos < 154 - preamble_length:
        return DECODE_ABORT_LENGTH

    b = packet_bits.bb[0]

    unknown1 = b[0] >> 4
    pressure = ((b[0] << 4) | (b[1] >> 4)) & 0xFF
    temperature = ((b[1] << 4) | (b[2] >> 4)) & 0xFF
    id_ = ((b[2] << 28) | (b[3] << 20) | (b[4] << 12) | (b[5] << 4) | (b[6] >> 4)) & 0xFFFFFFFF
    unknown2 = ((b[6] << 8) | b[7]) & 0xFF  # stored in a uint8_t

    # The last 3 bits in b[8] are beyond the packet length of 154 bits. Make them 000.
    crc = b[8] & (~0x7 & 0xFF)
    c = crc8(b, 8, 0x07, 0x76)
    if crc != c:
        return DECODE_FAIL_MIC

    id_str = "%08x" % id_
    unknown1_str = "%02x" % unknown1
    unknown2_str = "%03x" % unknown2
    raw = "%02x%02x%02x%02x%02x%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7], b[8])

    pressure_float = f32(pressure / f32(5.0))
    temperature_float = f32(temperature - f32(50.0))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Kia",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "unknown1", "", DATA_STRING, unknown1_str,
        "unknown2", "", DATA_STRING, unknown2_str,
        "pressure_PSI", "pressure", DATA_FORMAT, "%.1f PSI", DATA_DOUBLE, pressure_float,
        "temperature_C", "temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, temperature_float,
        "raw", "", DATA_STRING, raw,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_kia", name="Kia TPMS (-s 1000k)", modulation=FSK_PULSE_PCM, short_width=50, long_width=50,
        reset_limit=200,
        fields=["model", "type", "id", "unknown1", "unknown2", "pressure_PSI", "temperature_C", "raw", "mic"])
def tpms_kia_callback(decoder, bitbuffer):
    preamble_pattern = b"\xed\x71"
    preamble_length = 16

    ret = 0
    events = 0

    # Find a preamble with enough bits after it that it could be a complete packet
    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, preamble_length)
        if bitpos + 154 > bitbuffer.bits_per_row[0]:
            break
        ret = tpms_kia_decode(decoder, bitbuffer, 0, bitpos + preamble_length)
        if ret > 0:
            events += ret
        bitpos += 2

    return events if events > 0 else ret
