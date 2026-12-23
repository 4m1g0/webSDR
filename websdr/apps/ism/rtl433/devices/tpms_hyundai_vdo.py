"""Hyundai TPMS (VDO) FSK 10 byte Manchester encoded CRC-8 TPMS data.

Ported from rtl_433 src/devices/tpms_hyundai_vdo.c (GPL-2.0-or-later), Copyright (C) 2020 Todor Uzunov aka teou, TTiges,
2019 Andreas Spiess, 2017 Christian W. Zuckschwerdt <zany@triq.net>.

Packet nibbles:

    PRE    UU  IIIIIIII FR  PP TT BB  CC

- PRE = preamble is 55 55 55 56 (inverted: aa aa aa a9); U = state; I = sensor Id; F = Flags; R = repetition;
  P = Pressure X * 1.375 kPa; T = Temperature (deg C offset by 50); B = Battery and/or acceleration;
  C = CRC-8 with poly 0x07 init 0xaa, including the first byte (UU)
"""
from ..bit_util import crc8
from ..bitbuffer import BitBuffer
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_SANITY, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


def tpms_hyundai_vdo_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, packet_bits, 80)

    if packet_bits.bits_per_row[0] < 80:
        return DECODE_FAIL_SANITY  # too short to be a whole packet

    b = packet_bits.bb[0]

    crc = b[9]
    if crc8(b, 9, 0x07, 0xaa) != crc:
        return 0

    state = b[0]
    id_ = (b[1] << 24 | b[2] << 16 | b[3] << 8 | b[4]) & 0xFFFFFFFF
    flags = b[5] >> 4
    repeat = b[5] & 0x0f
    pressure = b[6]
    temperature = b[7]
    maybe_battery = b[8]

    id_str = "%08x" % id_

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Hyundai-VDO",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "state", "", DATA_INT, state,
        "flags", "", DATA_INT, flags,
        "repeat", "repetition", DATA_INT, repeat,
        "pressure_kPa", "pressure", DATA_FORMAT, "%.0f kPa", DATA_DOUBLE, pressure * 1.375,
        "temperature_C", "temp", DATA_FORMAT, "%.0f C", DATA_DOUBLE, temperature - 50.0,
        "maybe_battery", "", DATA_INT, maybe_battery,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_hyundai_vdo", name="Hyundai TPMS (VDO)", modulation=FSK_PULSE_PCM, short_width=52, long_width=52,
        reset_limit=150,
        fields=["model", "type", "id", "state", "flags", "repeat", "pressure_kPa", "temperature_C", "maybe_battery",
                "mic"])
def tpms_hyundai_vdo_callback(decoder, bitbuffer):
    # full preamble is 55 55 55 56 (inverted: aa aa aa a9)
    preamble_pattern = b"\xaa\xaa\xaa\xa9"

    ret = 0
    events = 0

    bitbuffer.invert()

    # Find a preamble with enough bits after it that it could be a complete packet
    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 32)
        if bitpos + 80 > bitbuffer.bits_per_row[0]:
            break
        ret = tpms_hyundai_vdo_decode(decoder, bitbuffer, 0, bitpos + 32)
        if ret > 0:
            events += ret
        bitpos += 2

    return events if events > 0 else ret
