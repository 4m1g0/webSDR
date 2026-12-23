"""Code Alarm - FRDPC2002 Car Remote (rolling code).

Ported from rtl_433 src/devices/code_alarm_car_remote.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

Data layout: PPPP uuuu bbbb IIIIIIII uuuu (32 bit all-zero preamble, 4 bit unknown, 4 bit button flags, 24 bit id
as XOR of 4 raw bytes, 4 bit unknown).
"""
from ..bit_util import add_bytes
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY,
                         OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device

# (name, values) in the order of the C button_map
_BUTTON_MAP = (
    ("Multiple", (0x7,)),
    ("Lock", (0x6, 0x4)),
    ("Panic", (0x1, 0x3)),
    ("Start", (0x0, 0x3)),
    ("Unlock", (0x5, 0x4)),
)


@device(key="code_alarm_frdpc2000_car_remote", name="Code Alarm FRDPC2002 Car Remote",
        modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=550, long_width=1100, reset_limit=1600, tolerance=100,
        fields=["model", "id", "button_code", "button_str", "data"])
def code_alarm_frdpc2000_car_remote_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] != 60:
        return DECODE_ABORT_LENGTH

    if bitbuffer.bb[0][0] != 0x00 or bitbuffer.bb[0][1] != 0x00:
        return DECODE_FAIL_SANITY

    bytes_ = bytearray(5)
    bitbuffer.extract_bytes(0, 19, bytes_, 40)
    bytes_sum = add_bytes(bytes_, 5)
    if bytes_sum == 0 or bytes_sum >= 0xff * 5:
        return DECODE_FAIL_SANITY

    code = bytearray(5)
    bitbuffer.extract_bytes(0, 23, code, 36)  # manual tied to FCC id states a 36bit rolling code

    data_str = "%02X%02X%02X%02X%02X" % tuple(bytes_)

    id_ = ((code[0] ^ code[1]) << 16) | ((code[1] ^ code[2]) << 8) | (code[2] ^ code[3])
    id_str = "%06X" % id_

    # parse button
    button = bytes_[0] >> 4
    names = []
    # iterate over the button-to-value map to record which button(s) are pressed
    for name, vals in _BUTTON_MAP:
        if button in vals:
            names.append(name)
    button_str = "; ".join(names) if names else "?"

    decoder.output_data(data_make(
        "model", "model", DATA_STRING, "CodeAlarm-FRDPC2002",
        "id", "ID", DATA_STRING, id_str,
        "button_code", "Button Code", DATA_INT, button,
        "button_str", "Button", DATA_STRING, button_str,
        "data", "Data", DATA_STRING, data_str))
    return 1
