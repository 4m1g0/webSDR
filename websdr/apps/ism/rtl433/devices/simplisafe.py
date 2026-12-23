"""Protocol of the SimpliSafe Sensors.

Ported from rtl_433 src/devices/simplisafe.c (GPL-2.0-or-later), Copyright (C) 2018 Adam Callis.
"""
from ..bit_util import reverse8
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_PIWM_DC)
from ..output import data_make
from ..registry import device


def ss_get_id(b):
    out = []
    # Change to least-significant-bit last (protocol uses least-significant-bit first) for hex representation
    for k in range(3, 8):
        c = reverse8(b[k])
        # If the character is not representable with a valid-ish ascii character, replace with ?.
        if c < 32 or c > 126:
            out.append("?")
            continue
        out.append(chr(c))
    return "".join(out)


def ss_sensor_parser(decoder, bitbuffer, row):
    b = bitbuffer.bb[row]

    # each row needs to have exactly 92 bits
    if bitbuffer.bits_per_row[row] != 92:
        return DECODE_ABORT_LENGTH

    seq = reverse8(b[8])
    state = reverse8(b[9])
    csum = reverse8(b[10])
    if ((seq + state) & 0xff) != csum:
        return DECODE_FAIL_MIC

    id_ = ss_get_id(b)

    if state == 1:
        extradata = "Contact Open"
    elif state == 2:
        extradata = "Contact Closed"
    elif state == 3:
        extradata = "Alarm Off"
    else:
        extradata = ""

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "SimpliSafe-Sensor",
        "id", "Device ID", DATA_STRING, id_,
        "seq", "Sequence", DATA_INT, seq,
        "state", "State", DATA_INT, state,
        "extradata", "Extra Data", DATA_STRING, extradata))
    return 1


def ss_pinentry_parser(decoder, bitbuffer, row):
    b = bitbuffer.bb[row]
    # In a keypad message the pin is encoded in bytes 10 and 11 with the digits each using 4 bits
    # However the bits are low order to high order
    pina = reverse8(b[10])
    pinb = reverse8(b[11])

    digits = [pina & 0xf, (pina & 0xf0) >> 4, pinb & 0xf, (pinb & 0xf0) >> 4]

    id_ = ss_get_id(b)
    extradata = "Disarm Pin: %x%x%x%x" % tuple(digits)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "SimpliSafe-Keypad",
        "id", "Device ID", DATA_STRING, id_,
        "seq", "Sequence", DATA_INT, b[9],
        "extradata", "Extra Data", DATA_STRING, extradata))
    return 1


def ss_keypad_commands(decoder, bitbuffer, row):
    b = bitbuffer.bb[row]

    if b[10] == 0x6a:
        extradata = "Arm System - Away"
    elif b[10] == 0xca:
        extradata = "Arm System - Home"
    elif b[10] == 0x3a:
        extradata = "Arm System - Canceled"
    elif b[10] == 0x2a:
        extradata = "Keypad Panic Button"
    elif b[10] == 0x86:
        extradata = "Keypad Menu Button"
    else:
        extradata = "Unknown Keypad: %02x" % b[10]

    id_ = ss_get_id(b)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "SimpliSafe-Keypad",
        "id", "Device ID", DATA_STRING, id_,
        "seq", "Sequence", DATA_INT, b[9],
        "extradata", "Extra Data", DATA_STRING, extradata))
    return 1


@device(key="ss_sensor",
        name="SimpliSafe Home Security System (May require disabling automatic gain for KeyPad decodes)",
        modulation=OOK_PULSE_PIWM_DC, short_width=500, long_width=1000, reset_limit=2200, tolerance=100,
        fields=["model", "id", "seq", "state", "extradata"])
def ss_sensor_callback(decoder, bitbuffer):
    # Require two identical rows.
    row = bitbuffer.find_repeated_row(2, 90)
    if row < 0:
        return DECODE_ABORT_EARLY

    # The row must start with 0xcc5f (0x33a0 inverted).
    b = bitbuffer.bb[row]
    if b[0] != 0xcc or b[1] != 0x5f:
        return DECODE_ABORT_EARLY

    bitbuffer.invert()

    if b[2] == 0x88:
        return ss_sensor_parser(decoder, bitbuffer, row)
    if b[2] == 0x66:
        return ss_pinentry_parser(decoder, bitbuffer, row)
    if b[2] == 0x44:
        return ss_keypad_commands(decoder, bitbuffer, row)
    decoder.logf(1, "ss_sensor_callback", "Unknown Message Type: %02x", b[2])
    return DECODE_ABORT_EARLY
