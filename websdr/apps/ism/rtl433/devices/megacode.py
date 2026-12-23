"""Decoder for Linear Megacode Garage & Gate Remotes.

Ported from rtl_433 src/devices/megacode.c (GPL-2.0-or-later), Copyright (C) 2021 Aaron Spangler <aaron777@gmail.com>.

Fixed (non-rolling) code. 24 frames of 6 ms, each with one 1 ms pulse whose position (first/second half) gives the bit.
"""
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="megacode", name="Linear Megacode Garage/Gate Remotes", modulation=OOK_PULSE_PCM, short_width=1000,
        long_width=1000, gap_limit=9000, reset_limit=20000,
        disabled=1,  # fixed code with no checksum, see issue #3611
        fields=["model", "id", "raw", "facility", "button"])
def megacode_callback(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(1, 144)
    if row < 0:
        return DECODE_ABORT_LENGTH
    l = bitbuffer.bits_per_row[row]
    if l < 136 or l > 148:
        return DECODE_ABORT_LENGTH

    raw = 0
    frame_counter = 0
    b = bitbuffer.bb[row]

    for i in range(l):
        if (b[i // 8] << (i % 8)) & 0x80:
            if (i + 4) % 6 > 2:
                raw |= 0x800000 >> ((i + 4) // 6)
            frame_counter += 1

    if frame_counter != 24:
        return DECODE_FAIL_SANITY

    facility = (raw >> 19) & 0xf
    id_ = (raw >> 3) & 0xffff
    button = raw & 0x7

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Megacode-Remote",
        "id", "Transmitter ID", DATA_INT, id_,
        "raw", "Raw", DATA_FORMAT, "%06X", DATA_INT, raw,
        "facility", "Facility Code", DATA_INT, facility,
        "button", "Button", DATA_INT, button))
    return 1
