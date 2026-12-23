"""Kerui PIR / Contact Sensor (also KERUI D026, water leak sensor WD51, Mini Pir P831).

Ported from rtl_433 src/devices/kerui.c (GPL-2.0-or-later), Copyright (C) 2016 Karl Lattimer.

Simple 24 bit fixed ID protocol (x1527 style). There is a leading sync bit with a wide gap which runs into the
preceding packet, it's ignored as 25th data bit.
"""
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_CMD_STR = {0xa: "motion", 0xe: "open", 0x7: "close", 0xb: "tamper", 0x5: "water", 0xf: "battery"}


@device(key="kerui", name="Kerui PIR / Contact Sensor", modulation=OOK_PULSE_PWM, short_width=420, long_width=960,
        gap_limit=1100, reset_limit=9900, tolerance=160,
        fields=["model", "id", "cmd", "motion", "opened", "tamper", "water", "battery_ok", "state"])
def kerui_callback(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(9, 25)  # expected are 25 packets, require 9
    if r < 0:
        return DECODE_ABORT_LENGTH
    if bitbuffer.bits_per_row[r] != 25:
        return DECODE_ABORT_LENGTH
    b = bitbuffer.bb[r]
    # No need to decode/extract values for simple test
    if not b[0] and not b[1] and not b[2]:
        decoder.log(2, "kerui_callback", "DECODE_FAIL_SANITY data all 0x00")
        return DECODE_FAIL_SANITY
    # invert bits, short pulse is 0, long pulse is 1
    b[0] = ~b[0] & 0xFF
    b[1] = ~b[1] & 0xFF
    b[2] = ~b[2] & 0xFF
    id_ = (b[0] << 12) | (b[1] << 4) | (b[2] >> 4)
    cmd = b[2] & 0x0F
    cmd_str = _CMD_STR.get(cmd)
    if cmd_str is None:
        return DECODE_ABORT_EARLY
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Kerui-Security",
        "id", "ID (20bit)", DATA_FORMAT, "0x%x", DATA_INT, id_,
        "cmd", "Command (4bit)", DATA_FORMAT, "0x%x", DATA_INT, cmd,
        "motion", "", DATA_COND, cmd == 0xa, DATA_INT, 1,
        "opened", "", DATA_COND, cmd == 0xe, DATA_INT, 1,
        "opened", "", DATA_COND, cmd == 0x7, DATA_INT, 0,
        "tamper", "", DATA_COND, cmd == 0xb, DATA_INT, 1,
        "water", "", DATA_COND, cmd == 0x5, DATA_INT, 1,
        "battery_ok", "Battery", DATA_COND, cmd == 0xf, DATA_INT, 0,
        "state", "State", DATA_STRING, cmd_str))
    return 1
