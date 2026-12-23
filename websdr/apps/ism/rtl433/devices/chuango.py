"""Chuango Security Technology (HS1527 compatible 24 bit fixed ID protocol; disabled by default).

Ported from rtl_433 src/devices/chuango.c (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark.
"""
from ..constants import DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device

_CMD_STR = {
    0xF: "?", 0xE: "?", 0xD: "Low Battery", 0xC: "Closing", 0xB: "24H Zone", 0xA: "Single Delay Zone", 0x9: "?",
    0x8: "Arm", 0x7: "Normal Zone", 0x6: "Home Mode Zone", 0x5: "On", 0x4: "Home Mode", 0x3: "Tamper",
    0x2: "Alarm", 0x1: "Disarm", 0x0: "Test",
}


@device(key="chuango", name="Chuango Security Technology", modulation=OOK_PULSE_PWM, short_width=568,
        long_width=1704, reset_limit=1800, sync_width=0, tolerance=160, disabled=1,
        fields=["model", "id", "cmd", "cmd_id"])
def chuango_callback(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] != 25:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[0]
    b[0] = ~b[0] & 0xFF
    b[1] = ~b[1] & 0xFF
    b[2] = ~b[2] & 0xFF

    # Validate package
    if (not (b[3] & 0x80)  # Last bit (MSB here) is always 1
            or (not b[0] and not b[1] and not (b[2] & 0xF0))):  # Reduce false positives. ID 0x00000 not supported
        return DECODE_ABORT_EARLY

    id_ = (b[0] << 12) | (b[1] << 4) | (b[2] >> 4)  # ID is 20 bits
    cmd = b[2] & 0x0F
    cmd_str = _CMD_STR.get(cmd, "")

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Chuango-Security",
        "id", "ID", DATA_INT, id_,
        "cmd", "CMD", DATA_STRING, cmd_str,
        "cmd_id", "CMD_ID", DATA_INT, cmd))
    return 1
