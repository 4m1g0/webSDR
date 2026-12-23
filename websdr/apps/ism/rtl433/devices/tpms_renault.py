"""FSK 9 byte Manchester encoded TPMS with CRC (Renault Clio, Captur, Zoe and maybe Dacia Sandero).

Ported from rtl_433 src/devices/tpms_renault.c (GPL-2.0-or-later), Copyright (C) 2017 Christian W. Zuckschwerdt <zany@triq.net>.

Packet nibbles:

    F F/P PP TT II II II ?? ?? CC

- F = flags; P = Pressure, 10 bit 0.75 kPa; I = id, 24-bit little-endian; T = Temperature in C, offset -30;
  ? = Unknown, mostly 0xffff; C = Checksum, CRC-8 truncated poly 0x07 init 0x00
"""
from ..bit_util import crc8
from ..bitbuffer import BitBuffer
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_STRING, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


def tpms_renault_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, packet_bits, 160)

    # require 72 data bits
    if packet_bits.bits_per_row[0] < 72:
        return 0  # DECODE_ABORT_LENGTH
    b = packet_bits.bb[0]

    # 0x83; 0x107 FOP-8; ATM-8; CRC-8P
    if crc8(b, 8, 0x07, 0x00) != b[8]:
        return 0  # DECODE_FAIL_MIC

    flags = b[0] >> 2
    id_ = b[5] << 16 | b[4] << 8 | b[3]  # little-endian
    pressure_raw = (b[0] & 0x03) << 8 | b[1]
    pressure_kpa = pressure_raw * 0.75
    temp_c = b[2] - 30

    flags_str = "%02x" % flags
    id_str = "%06x" % id_

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Renault",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "flags", "", DATA_STRING, flags_str,
        "pressure_kPa", "", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, pressure_kpa,
        "temperature_C", "", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temp_c),
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_renault", name="Renault TPMS", modulation=FSK_PULSE_PCM, short_width=52, long_width=52,
        reset_limit=150, fields=["model", "type", "id", "flags", "pressure_kPa", "temperature_C", "mic"])
def tpms_renault_callback(decoder, bitbuffer):
    # full preamble is 55 55 55 56 (inverted: aa aa aa a9)
    preamble_pattern = b"\xaa\xa9"  # 16 bits

    ret = 0
    events = 0

    bitbuffer.invert()

    for row in range(bitbuffer.num_rows):
        bitpos = 0
        # Find a preamble with enough bits after it that it could be a complete packet
        while True:
            bitpos = bitbuffer.search(row, bitpos, preamble_pattern, 16)
            if bitpos + 160 > bitbuffer.bits_per_row[row]:
                break
            ret = tpms_renault_decode(decoder, bitbuffer, row, bitpos + 16)
            if ret > 0:
                events += ret
            bitpos += 15

    return events if events > 0 else ret
