"""Compustar 1WG3R - Car Remote (fixed code).

Ported from rtl_433 src/devices/compustar_1wg3r.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

Data layout: IIII x bbbbbbbb iiiiiiii z (16 bit id, 3 unknown bits, 8 bit button code, 8 bit inverted button code,
1 unknown bit).
"""
from ..constants import DATA_INT, DATA_STRING, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device

_BUTTON_MAP = (
    ("Lock", (0x03, 0x05, 0x09, 0x0b, 0x0d, 0x0f, 0x1f, 0x17, 0x13, 0x15, 0x19, 0x1b, 0x1d)),
    ("Panic", (0x18,)),
    ("Start", (0x09, 0x0a, 0x0c, 0x0b, 0x0e, 0x0d, 0x04, 0x1f, 0x08, 0x19, 0x1a, 0x1c, 0x1b, 0x1e, 0x1d, 0x12)),
    ("Trunk", (0x05, 0x06, 0x0c, 0x0e, 0x0d, 0x1f, 0x17, 0x02, 0x15, 0x16, 0x1c, 0x1e, 0x1d, 0x08, 0x14)),
    ("Unlock", (0x03, 0x06, 0x0a, 0x0b, 0x0e, 0x1f, 0x07, 0x17, 0x13, 0x16, 0x1a, 0x1b, 0x1e)),
    ("Long Press", (0x23, 0x31, 0x13, 0x16, 0x17, 0x1a, 0x1b, 0x1e, 0x15, 0x16, 0x1c, 0x1e, 0x1d, 0x08, 0x14, 0x08,
                    0x19, 0x1a, 0x1c, 0x1b, 0x1e, 0x1d, 0x12, 0x13, 0x15, 0x19, 0x1b, 0x1d)),
)


@device(key="compustar_1wg3r", name="Compustar 1WG3R Car Remote", modulation=OOK_PULSE_PWM, short_width=708,
        long_width=1076, reset_limit=1532, sync_width=1448,
        fields=["model", "id", "button_code", "button_str", "mic"])
def compustar_1wg3r_decode(decoder, bitbuffer):
    # loop through all of the rows and only return unique valid results
    # programming mode will send a sequence of key presses all in one message
    events = 0
    previous_row = -1

    for current_row in range(bitbuffer.num_rows):
        b = bitbuffer.bb[current_row]

        # reset row count for the row separator
        if bitbuffer.bits_per_row[current_row] == 5 and (b[0] & 0xf8) == 0xf8:
            previous_row = -1
            continue

        # The message is 36 bits (I:16, x:3, b:8, i:8, z:1); reject short rows before reading b[0..4]
        if bitbuffer.bits_per_row[current_row] < 35:
            continue  # DECODE_ABORT_LENGTH;

        if (b[2] & 0xe0) != 0xe0 or (b[4] & 1) != 0x0:
            continue  # DECODE_ABORT_EARLY;

        if (b[0] == 0xff and b[1] == 0xff) or (b[0] == 0x00 and b[1] == 0x00):
            continue  # DECODE_FAIL_SANITY;

        id_ = (b[0] << 8) | b[1]
        id_str = "%04X" % id_

        button_inverse = ((b[2] << 3) & 0xff) | (b[3] >> 5)
        button = ((b[3] << 3) & 0xff) | (b[4] >> 5)
        if (~button_inverse & 0xff) != button:
            continue  # DECODE_FAIL_MIC;

        # parse button: iterate over the button-to-value map to record which button(s) are pressed
        names = []
        for name, vals in _BUTTON_MAP:
            if (button & 0x7f) in vals:
                names.append(name)
        matches = len(names)
        button_str = "; ".join(names) if names else "?"
        if button & 0x80:
            if matches:
                button_str += "; "
            button_str += "Secondary Mode"

        if previous_row >= 0 and bitbuffer.compare_rows(previous_row, current_row, 35):
            continue  # duplicate of previous valid message
        previous_row = current_row

        decoder.output_data(data_make(
            "model", "model", DATA_STRING, "Compustar-1WG3R",
            "id", "ID", DATA_STRING, id_str,
            "button_code", "Button Code", DATA_INT, button,
            "button_str", "Button", DATA_STRING, button_str,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        events += 1
    return events
