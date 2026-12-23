"""McPower Kinetic battery-less wall switch.

Ported from rtl_433 src/devices/mcpower_kinetic.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

FSK_PCM, 100 kbps. Each repeat is preceded by a 0xaaaa preamble:
ID:16h ?1b BUTTON_LEFT:1b BUTTON_RIGHT:1b ?1b COUNTER:4d FLAGS:8h CRC:16h (CRC-16 poly 0x1021 init 0xaa55).
"""
from ..bit_util import crc16
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="mcpower_kinetic", name="McPower Kinetic battery-less wall switch", modulation=FSK_PULSE_PCM,
        short_width=10, long_width=10, reset_limit=300,
        fields=["model", "id", "button_left", "button_right", "counter", "flags", "mic"])
def mcpower_kinetic_decode(decoder, bitbuffer):
    preamble = bytes([0xaa, 0xaa])

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    pos = bitbuffer.search(0, 0, preamble, 16)
    if pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY
    pos += 16

    if bitbuffer.bits_per_row[0] - pos < 48:
        return DECODE_ABORT_LENGTH

    b = bytearray(6)
    bitbuffer.extract_bytes(0, pos, b, 48)

    crc = crc16(b, 4, 0x1021, 0xaa55)
    crc_recv = (b[4] << 8) | b[5]
    if crc != crc_recv:
        decoder.logf(1, "mcpower_kinetic_decode", "CRC invalid %04x != %04x", crc, crc_recv)
        return DECODE_FAIL_MIC

    id_ = (b[0] << 8) | b[1]
    button_left = (b[2] >> 6) & 1
    button_right = (b[2] >> 5) & 1
    counter = b[2] & 0xf
    flags = b[3]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "McPower-Kinetic",
        "id", "", DATA_FORMAT, "%04x", DATA_INT, id_,
        "button_left", "Left button", DATA_INT, button_left,
        "button_right", "Right button", DATA_INT, button_right,
        "counter", "Counter", DATA_INT, counter,
        "flags", "Flags", DATA_FORMAT, "%02x", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
