"""Auriol AFT 77 B2 temperature sensor (sold at Lidl).

Ported from rtl_433 src/devices/auriol_aft77b2.c (GPL-2.0-or-later), Copyright (C) 2021 P. Tellenbach.

The sensor sends 68 bits at least 3 times, PPM modulated. Nibbles: ``[prefix] [0x05] [0x0C] [id0] [id1] [0x00] [flags]
[sign] [temp0] [temp1] [temp2] [0x00] [0x00] [sum] [sum] [lsrc] [lsrc]`` with an 8 bit sum and a Galois LFSR (bits
reflected, gen 0x83, key 0xEC).
"""
from ..bit_util import add_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device

GEN = 0x83
KEY = 0xEC
LEN = 8


def lsrc(frame, length):
    result = 0
    key = KEY
    for i in range(length):
        byte = frame[i]
        mask = 0x80
        while mask > 0:
            if (byte & mask) != 0:
                result ^= key
            if (key & 1) != 0:
                key = (key >> 1) ^ GEN
            else:
                key = key >> 1
            mask >>= 1
    return result


def search_row(bitbuffer):
    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] == 68:
            return row
    return -1


@device(key="auriol_aft77b2", name="Auriol AFT 77 B2 temperature sensor", modulation=OOK_PULSE_PPM, short_width=500,
        long_width=920, gap_limit=1104, reset_limit=2275, fields=["model", "id", "temperature_C", "mic"])
def auriol_aft77_b2_decode(decoder, bitbuffer):
    # Search a suitable row in the bit buffer
    row = search_row(bitbuffer)
    if row == -1:
        return DECODE_ABORT_EARLY
    ptr = bitbuffer.bb[row]

    # Check the prefix
    if ptr[0] != 0xA5:
        return DECODE_ABORT_EARLY

    # Drop the prefix and align the bytes
    frame = bytearray(LEN)
    for i in range(LEN):
        frame[i] = ((ptr[i] << 4) | (ptr[i + 1] >> 4)) & 0xFF

    # Check the sum
    if (add_bytes(frame, 6) & 0xFF) != frame[6]:
        return DECODE_FAIL_MIC
    # Check the lsrc
    if lsrc(frame, 6) != frame[7]:
        return DECODE_FAIL_MIC

    id_ = frame[1]
    temp_raw = (ptr[4] >> 4) * 100 + (ptr[4] & 0x0F) * 10 + (ptr[5] >> 4)
    if (ptr[3] & 0x08) != 0:
        temp_raw = -temp_raw

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Auriol-AFT77B2",
        "id", "", DATA_INT, id_,
        "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_raw * 0.1,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
