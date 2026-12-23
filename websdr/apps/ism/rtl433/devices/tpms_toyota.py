"""Toyota TPMS (FSK, differential Manchester, CRC-8 poly 0x07 init 0x80).

Ported from rtl_433 src/devices/tpms_toyota.c (GPL-2.0-or-later), Copyright (C) 2017 Christian W. Zuckschwerdt <zany@triq.net>.
"""
from ..bit_util import crc8
from ..bitbuffer import BitBuffer
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


def tpms_toyota_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()

    # skip the first 1 bit, i.e. raw "01" to get 72 bits
    start_pos = bitbuffer.differential_manchester_decode(row, bitpos, packet_bits, 80)
    if start_pos - bitpos < 144:
        return 0

    b = packet_bits.bb[0]

    crc = b[8]
    if crc8(b, 8, 0x07, 0x80) != crc:
        return 0

    id_ = (b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3]) & 0xFFFFFFFF
    status = (b[4] & 0x80) | (b[6] & 0x7f)  # status bit and 0 filler
    pressure1 = ((b[4] & 0x7f) << 1 | b[5] >> 7)
    temp = ((b[5] & 0x7f) << 1 | b[6] >> 7)
    pressure2 = b[7] ^ 0xff
    if pressure1 != pressure2:
        decoder.logf(1, "tpms_toyota_decode", "Toyota TPMS pressure check error: %02x vs %02x", pressure1, pressure2)
        return 0

    id_str = "%08x" % id_

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Toyota",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "status", "", DATA_INT, status,
        "pressure_PSI", "", DATA_DOUBLE, pressure1 * 0.25 - 7.0,
        "temperature_C", "", DATA_FORMAT, "%.0f C", DATA_DOUBLE, temp - 40.0,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_toyota", name="Toyota TPMS", modulation=FSK_PULSE_PCM, short_width=52, long_width=52,
        reset_limit=150, fields=["model", "type", "id", "status", "pressure_PSI", "temperature_C", "mic"])
def tpms_toyota_callback(decoder, bitbuffer):
    # full preamble is 0101 0101 0011 11 = 55 3c
    # could be shorter   11 0101 0011 11
    preamble_pattern = b"\xa9\xe0"  # 12 bits (but pass last bit to decode)

    ret = 0
    events = 0

    # Find a preamble with enough bits after it that it could be a complete packet
    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 12)
        if bitpos + 156 > bitbuffer.bits_per_row[0]:
            break
        ret = tpms_toyota_decode(decoder, bitbuffer, 0, bitpos + 11)
        if ret > 0:
            events += ret
        bitpos += 2

    return events if events > 0 else ret
