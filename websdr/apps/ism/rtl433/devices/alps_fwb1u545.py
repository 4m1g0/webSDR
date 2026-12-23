"""Alps FWB1U545 - Car Remote (FCC ID CWTWB1U545, OEM for Honda).

Ported from rtl_433 src/devices/alps_fwb1u545.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

Fixed code with an unencrypted sequence number, up to 4 buttons. Little endian data:
``PP IIIIIIII bbbbbbbb bbbbbbbb SSSS CC`` (8 bit preamble, 32 bit ID, button code and its copy, 16 bit sequence,
4 bit unknown).
"""
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, FSK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device

_BUTTONS = {0xe: "Lock", 0xc: "Panic", 0x5: "Panic Held", 0x1: "Unlock"}


@device(key="alps_fwb1u545_car_remote", name="Alps FWB1U545 Car Remote", modulation=FSK_PULSE_MANCHESTER_ZEROBIT,
        short_width=500, reset_limit=1500, fields=["model", "id", "button_code", "button_str", "sequence"])
def alps_fwb1u545_car_remote_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] != 76 or bitbuffer.num_rows > 1:
        return DECODE_ABORT_LENGTH
    b = bitbuffer.bb[0]

    # check preamble and button XOR
    if b[0] != 0x55 or b[5] != b[6]:
        return DECODE_FAIL_SANITY

    # parse payload
    id_ = (b[1] << 24) | (b[2] << 16) | (b[3] << 8) | b[4]
    if id_ == 0 or id_ == 0xffffffff:
        return DECODE_FAIL_SANITY
    id_str = "%08X" % id_
    button = b[5] >> 4
    sequence = (b[7] << 8) | b[8]
    button_str = _BUTTONS.get(button, "?")

    decoder.output_data(data_make(
        "model", "model", DATA_STRING, "Alps-FWB1U545",
        "id", "ID", DATA_STRING, id_str,
        "button_code", "Button Code", DATA_INT, button,
        "button_str", "Button", DATA_STRING, button_str,
        "sequence", "Sequence", DATA_INT, sequence))
    return 1
