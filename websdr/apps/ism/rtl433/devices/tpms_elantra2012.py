"""TPMS for Hyundai Elantra, Honda Civic (FSK 8 byte Manchester encoded TPMS with CRC8 checksum).

Ported from rtl_433 src/devices/tpms_elantra2012.c (GPL-2.0-or-later), Copyright (C) 2019 Kumar Vivek <kv2000in@gmail.com>.

Preamble is 111 0001 0101 0101 (0x7155). 64 bits Manchester encoded data.

    PPTT IDID IDID FFCC

- P: Pressure in (8 bit), offset +60 = pressure in kPa
- T: Temperature (8 bit), offset -50 = temp in C
- I: ID (32 bit)
- F: Flags (8 bit); S: storage bit, B: battery low bit, T: triggered bit
- C: CRC-8, poly 0x07, init 0x00
"""
from ..bit_util import crc8
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def tpms_elantra2012_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, packet_bits, 64)
    # require 64 data bits
    if packet_bits.bits_per_row[0] < 64:
        return DECODE_ABORT_LENGTH
    b = packet_bits.bb[0]

    if crc8(b, 8, 0x07, 0x00):
        return DECODE_FAIL_MIC

    id_ = ((b[2] << 24) | (b[3] << 16) | (b[4] << 8) | b[5]) & 0xFFFFFFFF
    flags = b[6]
    pressure_kpa = b[0] + 60
    temperature_c = b[1] - 50
    storage = (b[6] & 0x04) >> 2
    battery_low = (b[6] & 0x02) >> 1
    triggered = (b[6] & 0x01) >> 0

    id_str = "%08x" % id_
    flags_str = "%x" % flags

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Elantra2012",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, float(pressure_kpa),
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temperature_c),
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "triggered", "LF Triggered", DATA_INT, triggered,
        "storage", "Storage mode", DATA_INT, storage,
        "flags", "All Flags", DATA_STRING, flags_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_elantra2012", name="Elantra2012 TPMS", modulation=FSK_PULSE_PCM, short_width=49, long_width=49,
        reset_limit=200,
        fields=["model", "type", "id", "pressure_kPa", "temperature_C", "battery_ok", "triggered", "storage", "flags",
                "mic"])
def tpms_elantra2012_callback(decoder, bitbuffer):
    # Note that there is a (de)sync preamble of long/short, short/short, triple/triple,
    # i.e. 104 44, 52 48, 144 148 us pulse/gap.
    # preamble = 111000101010101 0x71 0x55
    preamble_pattern = b"\x71\x55"  # 16 bits

    ret = 0
    events = 0

    for row in range(bitbuffer.num_rows):
        bitpos = 0
        # Find a preamble with enough bits after it that it could be a complete packet
        while True:
            bitpos = bitbuffer.search(row, bitpos, preamble_pattern, 16)
            if bitpos + 128 > bitbuffer.bits_per_row[row]:
                break
            ret = tpms_elantra2012_decode(decoder, bitbuffer, row, bitpos + 16)
            if ret > 0:
                events += ret
            bitpos += 15

    return events if events > 0 else ret
