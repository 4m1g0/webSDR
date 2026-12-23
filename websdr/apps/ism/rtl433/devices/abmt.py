"""Amazon Basics Meat Thermometer. Manchester encoded PCM signal.

Ported from rtl_433 src/devices/abmt.c (GPL-2.0-or-later), Copyright (C) 2021 Benjamin Larsson.

    [00] {48} e4 00 a3 01 40 ff
    II 00 UU TT T0 FF

- I - power on random id, 0 - zeros, U - Unknown, T - bcd coded temperature, F - ones
"""
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_SANITY, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device

SYNC_PATTERN_START_OFF = 72


def bcd2int(bcd):
    """Convert two BCD encoded nibbles to an integer."""
    return 10 * (bcd >> 4) + (bcd & 0xF)


@device(key="abmt", name="Amazon Basics Meat Thermometer", modulation=OOK_PULSE_PCM, short_width=550,
        long_width=550, gap_limit=2000, reset_limit=5000, fields=["model", "id", "temperature_C"])
def abmt_callback(decoder, bitbuffer):
    packet_bits = BitBuffer()
    bitpos = 0
    sync_pattern = bytes([0x55, 0xAA, 0xAA])

    # Find repeats
    row = bitbuffer.find_repeated_row(4, 90)
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] > 120:
        return DECODE_ABORT_LENGTH

    # search for 24 bit sync pattern
    bitpos = bitbuffer.search(row, bitpos, sync_pattern, 24)

    # if sync is not found or sync is found with to little bits available, abort
    if bitpos == bitbuffer.bits_per_row[row] or bitpos < SYNC_PATTERN_START_OFF:
        return DECODE_FAIL_SANITY

    # sync bitstream
    bitbuffer.manchester_decode(row, bitpos - SYNC_PATTERN_START_OFF, packet_bits, 48)
    packet_bits.invert()

    b = packet_bits.bb[0]
    id_ = b[0]
    temp = bcd2int(b[3]) * 10 + bcd2int(b[4] >> 4)
    temp_c = float(temp)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Basics-Meat",
        "id", "Id", DATA_INT, id_,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c))
    return 1
