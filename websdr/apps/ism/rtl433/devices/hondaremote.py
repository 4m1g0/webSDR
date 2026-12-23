"""Honda Car Key.

Ported from rtl_433 src/devices/hondaremote.c (GPL-2.0-or-later), Copyright (C) 2016 Adrian Stevenson.

Identifies the button event, but does not attempt to decrypt the rolling code. Disabled by default (no MIC).
"""
from ..constants import DATA_INT, DATA_STRING, FSK_PULSE_PWM
from ..output import data_make
from ..registry import device

_COMMAND_CODE = ("boot", "unlock", "lock")


def get_command_codes(bytes_):
    command = (bytes_[46] - 0xAA) & 0xFF
    if command < len(_COMMAND_CODE):
        return _COMMAND_CODE[command]
    return "unknown"


@device(key="hondaremote", name="Honda Car Key", modulation=FSK_PULSE_PWM, short_width=250, long_width=500,
        reset_limit=2000, disabled=1, fields=["model", "id", "code"])
def hondaremote_callback(decoder, bitbuffer):
    for row in range(bitbuffer.num_rows):
        b = bitbuffer.bb[row]
        # Validate package
        if ((bitbuffer.bits_per_row[row] < 385 or bitbuffer.bits_per_row[row] > 394)
                or (b[0] != 0xFF or b[38] != 0xFF)):
            continue  # DECODE_ABORT_LENGTH

        code = get_command_codes(b)
        device_id = (b[44] << 8) | b[45]

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Honda-CarRemote",
            "id", "", DATA_INT, device_id,
            "code", "", DATA_STRING, code))
        return 1
    return 0
