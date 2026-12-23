"""Dickert MAHS433-01 remote control.

Ported from rtl_433 src/devices/dickert_mahs.c (GPL-2.0-or-later), Copyright (C) 2024 daubsi.

10 tristate dip switches + 8 factory symbols (36 logical bits after a leading "1" pulse symbol).
"""
from ..constants import DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="dickert_pwm", name="Dickert MAHS433-01 garage door remote control", modulation=OOK_PULSE_PWM,
        short_width=362, long_width=770, gap_limit=1064, reset_limit=12000, disabled=1,
        fields=["model", "id", "dipswitch", "facswitch"])
def dickert_pwm_decode(decoder, bitbuffer):
    # We only expect one row per transmission
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    num_bits = 36  # 10 dip switches (2 bits each) + 8 factory symbols (2 bits each)
    msg_len = num_bits + 1  # plus the leading single "1" pulse symbol
    if bitbuffer.bits_per_row[0] != msg_len:
        return DECODE_ABORT_LENGTH

    b = bytearray(5)
    # Skip the leading "1" pulse symbol, keep exactly the 36 logical bits
    bitbuffer.extract_bytes(0, 1, b, num_bits)

    trinary = ['-', '0', '?', '+']
    dip_s = ""
    fac_s = ""
    for field in range(18):
        byte_idx = field // 4
        nib = 3 - (field % 4)
        val = (b[byte_idx] >> (2 * nib)) & 0x3
        c = trinary[val]
        if field < 10:
            dip_s += c
        else:
            fac_s += c

    # The first 20 logical bits (10 dip switches) as a numeric id
    id_ = (b[0] << 12) | (b[1] << 4) | (b[2] >> 4)

    data = data_make(
        "model", "", DATA_STRING, "Dickert-MAHS433",
        "id", "", DATA_INT, id_,
        "dipswitch", "DIP switches", DATA_STRING, dip_s,
        "facswitch", "Factory code", DATA_STRING, fac_s,
        None)
    decoder.output_data(data)
    return 1
