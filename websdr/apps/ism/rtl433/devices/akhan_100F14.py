"""Akhan remote keyless entry system (HS1527 OTP encoder: preamble, 20 bit id and 4 data bits).

Ported from rtl_433 src/devices/akhan_100F14.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Note: simple 24 bit fixed ID protocol (x1527 style) and should be handled by the flex decoder.
"""
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_CMDS = {0x1: "0x1 (Lock)", 0x2: "0x2 (Unlock)", 0x4: "0x4 (Mute)", 0x8: "0x8 (Alarm)"}


@device(key="akhan_100F14", name="Akhan 100F14 remote keyless entry", modulation=OOK_PULSE_PWM, short_width=316,
        long_width=1020, reset_limit=1800, sync_width=0, tolerance=100,  # us, some variants run long pulses ~1100 us
        disabled=1,  # false positives with generic EV1527 devices
        fields=["model", "id", "data"])
def akhan_rke_callback(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] != 25:
        return DECODE_ABORT_LENGTH
    b = bitbuffer.bb[0]

    # invert bits, short pulse is 0, long pulse is 1
    b[0] = ~b[0] & 0xFF
    b[1] = ~b[1] & 0xFF
    b[2] = ~b[2] & 0xFF

    id_ = (b[0] << 12) | (b[1] << 4) | (b[2] >> 4)
    cmd = b[2] & 0x0F
    cmd_str = _CMDS.get(cmd)
    if cmd_str is None:
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Akhan-100F14",
        "id", "ID (20bit)", DATA_FORMAT, "0x%x", DATA_INT, id_,
        "data", "Data (4bit)", DATA_STRING, cmd_str))
    return 1
