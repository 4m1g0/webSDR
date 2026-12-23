"""Porsche Boxster/Cayman TPMS.

Ported from rtl_433 src/devices/tpms_porsche.c (GPL-2.0-or-later), Copyright (C) 2021 Christian W. Zuckschwerdt <zany@triq.net>.

FSK, differential Manchester, CRC-16 poly 0x1021 init 0xffff over 10 bytes; preamble {30}ccccccca.
"""
from ..bit_util import crc16, f32
from ..bitbuffer import BitBuffer
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


def tpms_porsche_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    bitbuffer.differential_manchester_decode(row, bitpos, packet_bits, 80)

    # make sure we decoded the expected number of bits
    if packet_bits.bits_per_row[0] < 80:
        return 0  # DECODE_FAIL_SANITY

    b = packet_bits.bb[0]

    # Checksum is CRC-16 poly 0x1021 init 0xffff over 8 bytes
    checksum = crc16(b, 10, 0x1021, 0xffff)
    if checksum != 0:
        return 0  # DECODE_FAIL_MIC

    id_ = (b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3]) & 0xFFFFFFFF
    pressure = b[4]
    temperature = b[5]
    flags = b[6] << 8 | b[7]

    pressure_kpa = pressure * 5 // 2 - 100
    temperature_c = temperature - 40

    id_str = "%08x" % id_

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Porsche",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, f32(pressure_kpa),
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, f32(temperature_c),
        "flags", "", DATA_FORMAT, "%04x", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_porsche", name="Porsche Boxster/Cayman TPMS", modulation=FSK_PULSE_PCM, short_width=52,
        long_width=52, reset_limit=150,
        fields=["model", "type", "id", "pressure", "temperature_C", "flags", "mic"])
def tpms_porsche_callback(decoder, bitbuffer):
    # Full preamble is {30}ccccccca (33333332).
    preamble_pattern = b"\x33\x33\x20"  # 20 bit

    events = 0

    # Find a preamble with enough bits after it that it could be a complete packet
    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 20)
        if bitpos + 100 > bitbuffer.bits_per_row[0]:
            break
        events += tpms_porsche_decode(decoder, bitbuffer, 0, bitpos + 20)
        bitpos += 2

    return events
