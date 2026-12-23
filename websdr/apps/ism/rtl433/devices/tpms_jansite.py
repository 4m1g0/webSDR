"""Jansite Solar TPMS (Internal/External) Model TY02S.

Ported from rtl_433 src/devices/tpms_jansite.c (GPL-2.0-or-later), Copyright (C) 2019 Andreas Spiess and Christian W. Zuckschwerdt <zany@triq.net>.

Data layout (nibbles):

    II II II IS PP TT CC

- I: 28 bit ID, S: 4 bit Status, P: 8 bit Pressure, T: 8 bit Temperature (deg. C offset by 50), C: 8 bit Checksum
- The preamble is 0xaa..aa9 (or 0x55..556 depending on polarity)
"""
from ..bitbuffer import BitBuffer
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_SANITY, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


def tpms_jansite_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, packet_bits, 56)

    if packet_bits.bits_per_row[0] < 56:
        return DECODE_FAIL_SANITY

    b = packet_bits.bb[0]

    # TODO: validate checksum
    id_ = (b[0] << 20 | b[1] << 12 | b[2] << 4 | b[3] >> 4) & 0xFFFFFFFF
    flags = b[3] & 0x0F
    pressure = b[4]
    temperature = b[5]

    id_str = "%07x" % id_
    code_str = "%02x%02x%02x%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3], b[4], b[5], b[6])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Jansite",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "flags", "", DATA_INT, flags,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.0f kPa", DATA_DOUBLE, pressure * 1.7,
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, temperature - 50.0,
        "code", "", DATA_STRING, code_str))
    return 1


@device(key="tpms_jansite", name="Jansite TPMS Model TY02S", modulation=FSK_PULSE_PCM, short_width=52, long_width=52,
        reset_limit=150, disabled=1,
        fields=["model", "type", "id", "flags", "pressure_kPa", "temperature_C", "code"])
def tpms_jansite_callback(decoder, bitbuffer):
    # full preamble is
    # 0101 0101  0101 0101  0101 0101  0101 0110 = 55 55 55 56
    preamble_pattern = b"\xaa\xaa\xa9"  # after invert

    ret = 0
    events = 0

    bitbuffer.invert()

    # Find a preamble with enough bits after it that it could be a complete packet
    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 24)
        if bitpos + 80 > bitbuffer.bits_per_row[0]:
            break
        ret = tpms_jansite_decode(decoder, bitbuffer, 0, bitpos + 24)
        if ret > 0:
            events += ret
        bitpos += 2

    return events if events > 0 else ret
