"""Visonic powercode sensors.

Ported from rtl_433 src/devices/visonic_powercode.c (GPL-2.0-or-later), Copyright (C) 2020 Maxwell Lock.
"""
from ..bit_util import xor_bytes
from ..constants import DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="visonic_powercode", name="Visonic powercode", modulation=OOK_PULSE_PWM, short_width=400, long_width=800,
        gap_limit=900, reset_limit=5000,
        fields=["model", "id", "tamper", "alarm", "battery_ok", "else", "restore", "supervised", "spidernet",
                "repeater", "mic"])
def visonic_powercode_decode(decoder, bitbuffer):
    msg = bytearray(32)

    # 37 bits expected, 6 packet repetitions, accept 2
    row = bitbuffer.find_repeated_row(2, 37)

    # exit if anything other than one row returned (-1 if failed)
    if row == -1:
        return DECODE_ABORT_LENGTH

    # exit if incorrect number of bits in row or none
    if bitbuffer.bits_per_row[row] != 37:
        return DECODE_ABORT_LENGTH

    # extract message, drop leading start bit, include trailing LRC nibble
    bitbuffer.extract_bytes(row, 1, msg, 36)

    # No need to decode/extract values for simple test
    if not msg[0] and not msg[1] and not msg[2] and not msg[3] and not msg[4]:
        decoder.log(2, "visonic_powercode_decode", "DECODE_FAIL_SANITY data all 0x00")
        return DECODE_FAIL_SANITY

    lrc = xor_bytes(msg, 5)
    if ((lrc >> 4) ^ (lrc & 0xf)) != 0:
        return DECODE_FAIL_MIC

    decoder.logf(2, "visonic_powercode_decode", "data byte is %02x", msg[3])

    # format device id
    id_str = "%02x%02x%02x" % (msg[0], msg[1], msg[2])

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Visonic-Powercode",
        "id", "ID", DATA_STRING, id_str,
        "tamper", "Tamper", DATA_INT, 1 if (0x80 & msg[3]) == 0x80 else 0,
        "alarm", "Alarm", DATA_INT, 1 if (0x40 & msg[3]) == 0x40 else 0,
        "battery_ok", "Battery", DATA_INT, 0 if (0x20 & msg[3]) == 0x20 else 1,
        "else", "Else", DATA_INT, 1 if (0x10 & msg[3]) == 0x10 else 0,
        "restore", "Restore", DATA_INT, 1 if (0x08 & msg[3]) == 0x08 else 0,
        "supervised", "Supervised", DATA_INT, 1 if (0x04 & msg[3]) == 0x04 else 0,
        "spidernet", "Spidernet", DATA_INT, 1 if (0x02 & msg[3]) == 0x02 else 0,
        "repeater", "Repeater", DATA_INT, 1 if (0x01 & msg[3]) == 0x01 else 0,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
