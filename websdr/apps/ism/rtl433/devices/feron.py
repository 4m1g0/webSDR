"""Feron LED light remotes.

Ported from rtl_433 src/devices/feron.c (GPL-2.0-or-later), Copyright (C) 2026 Cristi Libotean <eblis102@gmail.com>.

433.92 MHz, PWM coded; a message is 32 bits (``IIII CC XX``: 16 bit id, 8 bit command, command inverted), repeated.
Two identical messages are required.
"""
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="feron", name="Feron LED light remotes", modulation=OOK_PULSE_PWM, short_width=350, long_width=750,
        gap_limit=2000, reset_limit=10000, tolerance=150, disabled=1,  # weak integrity check
        fields=["model", "id", "command", "mic"])
def feron_decode(decoder, bitbuffer):
    bitbuffer.invert()

    # The 500 us end pulse can be sliced as a 33rd bit, compare the first 32 bits
    row = -1
    i = 0
    while i < bitbuffer.num_rows and row < 0:
        if bitbuffer.bits_per_row[i] != 32 and bitbuffer.bits_per_row[i] != 33:
            i += 1
            continue
        for j in range(i + 1, bitbuffer.num_rows):
            ri = bitbuffer.bb[i]
            rj = bitbuffer.bb[j]
            if (bitbuffer.bits_per_row[j] in (32, 33) and ri[0] == rj[0] and ri[1] == rj[1] and ri[2] == rj[2]
                    and ri[3] == rj[3]):
                row = i
                break
        i += 1
    if row < 0:
        return DECODE_ABORT_EARLY

    b = bitbuffer.bb[row]

    # Command and inverted command
    if (b[2] ^ b[3]) != 0xff:
        return DECODE_FAIL_MIC

    id_ = (b[0] << 8) | b[1]
    command = b[2]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Feron-Remote",
        "id", "", DATA_FORMAT, "%04x", DATA_INT, id_,
        "command", "Command", DATA_FORMAT, "%02x", DATA_INT, command,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
