"""Gear Hive / unbranded aftermarket TPMS sensor using a CMT2220LY receiver module at 433.92 MHz.

Ported from rtl_433 src/devices/tpms_gear_hive.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

OOK with Manchester encoding (MC_ZEROBIT). The Manchester-decoded bitstream consists of a preamble of zeros,
the sync word 0x2594 (16 bits), 9 payload bytes differentially XOR encoded (seeded from sync byte 0x94) and 2 padding bits.

Data layout (nibbles):

    CC CS II II II PP TT KK
"""
from ..bit_util import f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY,
                         OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


def tmps_gear_hive_decode(decoder, bitbuffer, row, bitpos):
    payload_start = bitpos + 16
    remaining_bits = (bitbuffer.bits_per_row[row] - payload_start) & 0xFFFFFFFF

    if remaining_bits < 72:
        return DECODE_ABORT_LENGTH

    raw = bytearray(9)
    bitbuffer.extract_bytes(row, payload_start, raw, 72)

    # Differential XOR decode, seeded from sync byte 0x94
    p = [0] * 9
    p[0] = raw[0] ^ 0x94
    for i in range(1, 9):
        p[i] = raw[i] ^ raw[i - 1]

    # Sanity checks
    if (p[6] & 0x3c) != 0x20:
        return DECODE_FAIL_SANITY
    if (p[7] & 0x3f) != 0x35:
        return DECODE_FAIL_SANITY

    sensor_class = p[1] & 0x0f
    counter = ((p[1] >> 4) << 8) | p[0]
    id_ = (p[2] << 16) | (p[3] << 8) | p[4]

    pressure_raw = p[5]
    base = (80 + sensor_class * 64) & 0xff
    pressure_kpa = f32(float((pressure_raw - base + 256) & 0xff) * f32(6.25))

    temp_bits = (p[7] >> 6) | ((p[6] & 0x03) << 2)
    temp_c = f32(float(temp_bits) + 21.0)

    id_str = "%06x" % id_

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Gear-Hive",
        "type", "Type", DATA_STRING, "TPMS",
        "id", "ID", DATA_STRING, id_str,
        "counter", "Counter", DATA_INT, counter,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.0f kPa", DATA_DOUBLE, pressure_kpa,
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


@device(key="tmps_gear_hive", name="Gear Hive TPMS sensor", modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=120,
        long_width=224, gap_limit=0, reset_limit=800,
        fields=["model", "type", "id", "counter", "pressure_kPa", "temperature_C", "mic"])
def tmps_gear_hive_callback(decoder, bitbuffer):
    sync_pattern = b"\x25\x94"  # 16 bits

    ret = 0
    events = 0

    for row in range(bitbuffer.num_rows):
        bitpos = 0
        while True:
            bitpos = bitbuffer.search(row, bitpos, sync_pattern, 16)
            if bitpos + 16 + 72 > bitbuffer.bits_per_row[row]:
                break
            ret = tmps_gear_hive_decode(decoder, bitbuffer, row, bitpos)
            if ret > 0:
                events += ret
            bitpos += 16

    return events if events > 0 else ret
