"""Jansite Solar TPMS Solar Model.

Ported from rtl_433 src/devices/tpms_jansite_solar.c (GPL-2.0-or-later), Copyright (C) 2021 Benjamin Larsson.

Signal is Manchester encoded, an 11 byte message. Data layout (nibbles):

    SS SS II II II 00 TT PP 00 CC CC

- S: 16 bits sync word, 0xdd33; I: 24 bits ID; T: 8 bit Temperature (deg. C offset by 55); P: 8 bit Pressure;
  C: 16 bit CRC (CRC-16/BUYPASS)
- The preamble is 0xa6, 0xa6, 0x5a
"""
from ..bit_util import crc16, f32
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def tpms_jansite_solar_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, packet_bits, 88)
    packet_bits.invert()

    if packet_bits.bits_per_row[0] < 88:
        return DECODE_FAIL_SANITY

    b = packet_bits.bb[0]

    # Check for sync
    if (b[0] << 8 | b[1]) != 0xdd33:
        return DECODE_FAIL_SANITY

    # Check crc
    crc_calc = crc16(bytes(b[2:9]), 7, 0x8005, 0x0000)
    if ((b[9] << 8) | b[10]) != crc_calc:
        decoder.logf(1, "tpms_jansite_solar_decode", "CRC mismatch %04x vs %02x %02x", crc_calc, b[9], b[10])
        return DECODE_FAIL_MIC

    id_ = b[2] << 16 | b[3] << 8 | b[4]
    flags = b[5]
    temperature = b[6]
    pressure = b[7]

    id_str = "%06x" % id_
    code_str = "%02x%02x%02x%02x%02x%02x%02x%02x%02x" % (b[2], b[3], b[4], b[5], b[6], b[7], b[8], b[9], b[10])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Jansite-Solar",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "flags", "", DATA_INT, flags,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.0f kPa", DATA_DOUBLE, f32(float(pressure) * f32(1.6)),
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, f32(float(temperature)) - 55.0,
        "code", "", DATA_STRING, code_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_jansite_solar", name="Jansite TPMS Model Solar", modulation=FSK_PULSE_PCM, short_width=51,
        long_width=51, reset_limit=5000,
        fields=["model", "type", "id", "flags", "pressure_kPa", "temperature_C", "code", "mic"])
def tpms_jansite_solar_callback(decoder, bitbuffer):
    preamble_pattern = b"\xa6\xa6\x5a"

    ret = 0
    events = 0

    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 24)
        if bitpos + 80 > bitbuffer.bits_per_row[0]:
            break
        ret = tpms_jansite_solar_decode(decoder, bitbuffer, 0, bitpos)
        if ret > 0:
            events += ret
        bitpos += 2

    return events if events > 0 else ret
