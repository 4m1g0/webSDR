"""Markisol (a.k.a E-Motion, BOFU, Rollerhouse, BF-30x, BF-415) curtains remote.

Ported from rtl_433 src/devices/markisol.c (GPL-2.0-or-later), Copyright (C) 2021 Dan Stahlke <dan@stahlke.org>.

OOK_PULSE_PWM, 40 bits after a sync frame that is read as an extra (41st) bit: 16 bit remote ID, 16 bit channel/zone/
control, 8 bit checksum (all bytes sum to 1).
"""
from ..bit_util import reverse8
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_CONTROL_STRS = [
    "Limit (0)",  # seems like Limit=0 for channel=1, otherwise Limit=13
    "Down (1)",
    "? (2)",
    "H-Down (3)",
    "Confirm (4)",
    "Stop (5)",
    "? (6)",
    "? (7)",
    "? (8)",
    "? (9)",
    "? (10)",
    "? (11)",
    "Up (12)",
    "Limit (13)",
    "H-Up (14)",
    "? (15)",
]


@device(key="markisol", name="Markisol, E-Motion, BOFU, Rollerhouse, BF-30x, BF-415 curtain remote",
        modulation=OOK_PULSE_PWM, short_width=368, long_width=704, sync_width=5628, gap_limit=2000, reset_limit=2000,
        disabled=1,  # excessive false positives, see issue #3611
        fields=["model", "id", "control", "channel", "zone", "mic"])
def markisol_decode(decoder, bitbuffer):
    buf = [0] * 5
    cksum = 0
    got_proper_row_length = False
    for i in range(bitbuffer.num_rows):
        decoder.logf(1, "markisol_decode", "bits_per_row[%d] = %d", i, bitbuffer.bits_per_row[i])
        if bitbuffer.bits_per_row[i] == 41 or bitbuffer.bits_per_row[i] == 42:
            b = bitbuffer.bb[i]
            for j in range(5):
                buf[j] = ((b[j] << 1) + (b[j + 1] >> 7)) & 0xFF  # shift stream to discard spurious first bit
                buf[j] = ~reverse8(buf[j]) & 0xFF
                cksum = (cksum + buf[j]) & 0xFF
            got_proper_row_length = True
            break

    if not got_proper_row_length:
        return DECODE_ABORT_EARLY

    decoder.logf(1, "markisol_decode", "%02x %02x %02x %02x %02x cksum=%02x", buf[0], buf[1], buf[2], buf[3], buf[4],
                 cksum)

    if cksum != 1:
        return DECODE_FAIL_MIC

    address = (buf[0] << 8) | buf[1]
    channel = buf[2] & 0xf
    control = ((buf[2] >> 4) & ~2) | ((buf[3] & 0x10) >> 3)
    zone = ((buf[2] & 0x20) >> 5) + ((buf[3] & 0x80) >> 6) + 1

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Markisol",
        "id", "", DATA_FORMAT, "%04X", DATA_INT, address,
        "control", "Control", DATA_STRING, _CONTROL_STRS[control],
        "channel", "Channel", DATA_INT, channel,
        "zone", "Zone", DATA_INT, zone,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
