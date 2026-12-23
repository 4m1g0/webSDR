"""iDo 117 and 111 rolling code gate remotes.

Ported from rtl_433 src/devices/ido.c (GPL-2.0-or-later), Copyright (C) 2026 Cristi Libotean <eblis102@gmail.com>.

PPM coded, 450 us pulses, a 1 bit is a 450 us gap, a 0 bit is a 1450 us gap. A message is a 4.5 ms pulse and a
4.5 ms gap, then 48 bits. Data layout, sent LSB first, fix part then hop part:
    SSSSSSSSSSSSSSSSSSSS BBBB HHHHHHHHHHHHHHHHHHHHHHHH
There is no integrity check, so two messages with the same fix part are required.
"""
from ..bit_util import reverse8
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="ido", name="iDo 117/111 gate remotes", modulation=OOK_PULSE_PPM, short_width=450, long_width=1450,
        gap_limit=3000, reset_limit=10000, tolerance=300, disabled=1,
        fields=["model", "id", "button", "encrypted"])
def ido_decode(decoder, bitbuffer):
    bitbuffer.invert()
    # First row of 48 bits with a second row of the same fix part
    row = -1
    i = 0
    while i < bitbuffer.num_rows and row < 0:
        if bitbuffer.bits_per_row[i] != 48:
            i += 1
            continue
        for j in range(i + 1, bitbuffer.num_rows):
            ri = bitbuffer.bb[i]
            rj = bitbuffer.bb[j]
            if bitbuffer.bits_per_row[j] == 48 and ri[0] == rj[0] and ri[1] == rj[1] and ri[2] == rj[2]:
                row = i
                break
        i += 1
    if row < 0:
        return DECODE_ABORT_EARLY
    b = bitbuffer.bb[row]
    fix = (reverse8(b[2]) << 16) | (reverse8(b[1]) << 8) | reverse8(b[0])
    hop = (reverse8(b[5]) << 16) | (reverse8(b[4]) << 8) | reverse8(b[3])
    # Reject all zero and all one fix parts
    if fix == 0 or fix == 0xffffff:
        return DECODE_FAIL_SANITY
    serial = fix & 0xfffff
    button = fix >> 20
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "iDo-Remote",
        "id", "", DATA_STRING, "%05X" % serial,
        "button", "Button", DATA_INT, button,
        "encrypted", "", DATA_STRING, "%06X" % hop))
    return 1
