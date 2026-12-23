"""Microchip HCS200/HCS300 KeeLoq Code Hopping Encoder based remotes.

Ported from rtl_433 src/devices/hcs200.c (GPL-2.0-or-later), Copyright (C) 2019, 667bdrm.

66 bits transmitted, LSB first: 0-31 encrypted portion, 32-59 serial number, 60-63 button status (S3, S0, S1, S2),
64 battery low, 65 fixed 1. The warm-up of 12 short pulses is followed by a long 4400 us gap; two packets with a
17500 us gap.
"""
from ..bit_util import reverse8
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY,
                         FSK_PULSE_PWM, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_FIELDS = ["model", "id", "battery_ok", "button", "learn", "repeat", "encrypted"]


def hcs200_callback(decoder, bitbuffer):
    # Reject codes of wrong length
    if bitbuffer.bits_per_row[0] != 12 or bitbuffer.bits_per_row[1] != 66:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[0]
    # Reject codes with an incorrect preamble (expected 0xfff)
    if b[0] != 0xff or (b[1] & 0xf0) != 0xf0:
        decoder.log(2, "hcs200_callback", "Preamble not found")
        return DECODE_ABORT_EARLY

    # Second row is data
    b = bitbuffer.bb[1]

    # No need to decode/extract values for simple test
    if (b[1] == 0xff and b[2] == 0xff and b[3] == 0xff and b[4] == 0xff
            and b[5] == 0xff and b[6] == 0xff and b[7] == 0xff):
        decoder.log(2, "hcs200_callback", "DECODE_FAIL_SANITY data all 0xff")
        return DECODE_FAIL_SANITY

    # The transmission is LSB first, big endian.
    encrypted = (reverse8(b[3]) << 24) | (reverse8(b[2]) << 16) | (reverse8(b[1]) << 8) | reverse8(b[0])
    serial = (reverse8(b[7] & 0xf0) << 24) | (reverse8(b[6]) << 16) | (reverse8(b[5]) << 8) | reverse8(b[4])
    btn = b[7] & 0x0f
    btn_num = (btn & 0x08) | ((btn & 0x01) << 2) | (btn & 0x02) | ((btn & 0x04) >> 2)  # S3, S0, S1, S2
    learn = int((b[7] & 0x0f) == 0x0f)
    battery_low = int((b[8] & 0x80) == 0x80)
    repeat = int((b[8] & 0x40) == 0x40)

    encrypted_str = "%08X" % encrypted
    serial_str = "%07X" % serial

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Microchip-HCS200",
        "id", "", DATA_STRING, serial_str,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "button", "Button", DATA_INT, btn_num,
        "learn", "Learn mode", DATA_INT, learn,
        "repeat", "Repeat", DATA_INT, repeat,
        "encrypted", "", DATA_STRING, encrypted_str))
    return 1


device(key="hcs200", name="Microchip HCS200/HCS300 KeeLoq Hopping Encoder based remotes", modulation=OOK_PULSE_PWM,
       short_width=400, long_width=800, gap_limit=1500, reset_limit=9000, tolerance=0, fields=_FIELDS)(hcs200_callback)
device(key="hcs200_fsk", name="Microchip HCS200/HCS300 KeeLoq Hopping Encoder based remotes (FSK)",
       modulation=FSK_PULSE_PWM, short_width=400, long_width=800, gap_limit=1500, reset_limit=9000, tolerance=0,
       fields=_FIELDS)(hcs200_callback)
