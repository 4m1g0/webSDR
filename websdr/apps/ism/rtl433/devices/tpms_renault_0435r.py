"""Renault 0435R TPMS (FSK 9 byte Manchester encoded, 8 bit xor checksum).

Ported from rtl_433 src/devices/tpms_renault_0435r.c (GPL-2.0-or-later), Copyright (C) 2021 Tomas Ebenlendr <ebik@ucw.cz>.
"""
from ..bit_util import xor_bytes
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def tpms_renault_0435r_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, packet_bits, 160)

    # require 72 data bits
    if packet_bits.bits_per_row[0] < 72:
        return DECODE_ABORT_EARLY
    b = packet_bits.bb[0]

    # check checksum (checksum8 xor)
    chk = xor_bytes(b, 9)
    if chk != 0:
        return DECODE_FAIL_MIC

    tick = b[8] & 0x7f
    has_tick = b[8] >> 7

    # Sensor begins with has_tick = 1, and tick = 0. Value tick >= 30 is never sent.
    if b[8] and (not has_tick or tick > 30):
        return DECODE_FAIL_SANITY

    flags = b[3]
    pressure_raw = b[4]
    pressure_kpa = pressure_raw / 0.75
    temp_c = b[5] - 50
    rad_acc = b[6] * 5

    id_str = "%02x%02x%02x" % (b[0], b[1], b[2])
    flags_str = "%02x" % flags

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Renault-0435R",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "flags", "", DATA_STRING, flags_str,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, pressure_kpa,
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temp_c),
        "centrifugal_acc", "Centrifugal Acceleration", DATA_FORMAT, "%.0f m/s2", DATA_DOUBLE, float(rad_acc),
        "mic", "", DATA_STRING, "CHECKSUM",
        "has_tick", "", DATA_INT, has_tick,
        # set to negative value when has_tick == 0 (invert bit 7)
        "tick", "", DATA_INT, tick - 0x80 * (1 - has_tick)))
    return 1


@device(key="tpms_renault_0435r", name="Renault 0435R TPMS", modulation=FSK_PULSE_PCM, short_width=52, long_width=52,
        reset_limit=150,
        fields=["model", "type", "id", "flags", "pressure_kPa", "temperature_C", "centrifugal_acc", "mic", "has_tick",
                "tick"])
def tpms_renault_0435r_callback(decoder, bitbuffer):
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
            ret = tpms_renault_0435r_decode(decoder, bitbuffer, row, bitpos + 16)
            if ret > 0:
                events += ret
            bitpos += 15

    return events if events > 0 else ret
