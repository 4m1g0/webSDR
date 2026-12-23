"""MIC 6SC2 - Car Remote (315 MHz).

Ported from rtl_433 src/devices/mic6sc2_car_remote.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

Rolling code message, bytes are reflected: PPPP EEEEEEEE bbbb uuuu SSSS CC (preamble, encrypted, button, unknown,
sequence, checksum).
"""
from ..bit_util import reverse8, xor_bytes
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device

_BUTTONS = {0x1: "Unlock", 0x2: "Lock", 0x3: "Trunk", 0x4: "Panic"}


@device(key="six_sc_two_car_remote", name="MIC 6SC2 Car Remote (-f 315.1M)", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=250, reset_limit=10000,
        fields=["model", "encrypted", "button_code", "button_str", "sequence", "mic"])
def six_sc_two_car_remote_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(1, 48)
    if row < 0:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[row] > 88:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]

    if b[0] != 0x55 or b[1] != 0x54:
        return DECODE_FAIL_SANITY

    if xor_bytes(b[2:], 9):
        return DECODE_FAIL_MIC

    # The transmission is LSB first, big endian.
    encrypted = (reverse8(b[5]) << 24) | (reverse8(b[4]) << 16) | (reverse8(b[3]) << 8) | reverse8(b[2])
    button = reverse8(b[6]) & 0xf
    sequence = (reverse8(b[8]) << 8) | reverse8(b[7])

    encrypted_str = "%08X" % encrypted
    button_str = _BUTTONS.get(button, "?")

    decoder.output_data(data_make(
        "model", "model", DATA_STRING, "MIC6SC2-CarRemote",
        "encrypted", "", DATA_STRING, encrypted_str,
        "button_code", "Button Code", DATA_INT, button,
        "button_str", "Button", DATA_STRING, button_str,
        "sequence", "Sequence", DATA_INT, sequence,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
