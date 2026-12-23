"""Paradox Magellan wireless security sensors (door contacts, motion, smoke, remotes), 433.92 MHz.

Ported from rtl_433 src/devices/paradox_magellan.c (GPL-2.0-or-later), Copyright (C) 2026 Cristi Libotean
<eblis102@gmail.com>.

OOK PWM, short 200 us is 1, long 400 us is 0. 32 data bits, all fields LSB first: SS SS EE CC (16 bit serial, event
(type/state), CRC-8 poly 0x31 init 0 over the 3 bytes as sent). Protocol from the Flipper Zero firmware magellan.c.
"""
from ..bit_util import crc8, reverse8
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="paradox_magellan", name="Paradox Magellan security sensors", modulation=OOK_PULSE_PWM, short_width=200,
        long_width=400, sync_width=1000,
        reset_limit=1000,  # above the 400 us bit gap, ends the package on the ~40 ms message gap
        fields=["model", "id", "subtype", "event", "alarm", "tamper", "battery_ok", "mic"])
def paradox_magellan_decode(decoder, bitbuffer):
    ret = DECODE_ABORT_EARLY
    # data row follows the start (sync) pulse, the row before it ends in the preamble
    for row in range(1, bitbuffer.num_rows):
        len_ = bitbuffer.bits_per_row[row]
        pre = bitbuffer.bits_per_row[row - 1]
        if not bitbuffer.syncs_before_row[row] or (len_ != 32 and len_ != 33):
            ret = DECODE_ABORT_LENGTH
            continue

        # at least 10 preamble bits, all 1
        p = bytearray(2)
        if pre < 10:
            ret = DECODE_ABORT_EARLY
            continue
        bitbuffer.extract_bytes(row - 1, pre - 10, p, 10)
        if p[0] != 0xff or (p[1] & 0xc0) != 0xc0:
            ret = DECODE_ABORT_EARLY
            continue

        b = bytearray(4)
        bitbuffer.extract_bytes(row, 0, b, 32)

        if not b[0] and not b[1] and not b[2]:
            ret = DECODE_FAIL_SANITY
            continue

        if crc8(b, 3, 0x31, 0x00) != b[3]:
            ret = DECODE_FAIL_MIC
            continue

        id_ = (reverse8(b[1]) << 8) | reverse8(b[0])
        event = reverse8(b[2])
        type_ = event >> 4
        state = event & 0x0f

        subtype = ""
        if type_ == 1:
            subtype = "door"
        elif type_ == 2:
            subtype = "motion"
        elif type_ == 3:
            subtype = "smoke"
        elif 4 <= type_ <= 7:
            subtype = "remote"

        sensor = 1 <= type_ <= 3

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Paradox-Magellan",
            "id", "", DATA_FORMAT, "%04x", DATA_INT, id_,
            "subtype", "Type", DATA_COND, bool(subtype), DATA_STRING, subtype,
            "event", "Event", DATA_FORMAT, "%02x", DATA_INT, event,
            "alarm", "Alarm", DATA_COND, sensor and state <= 3, DATA_INT, state & 1,
            "tamper", "Tamper", DATA_COND, sensor and state <= 3, DATA_INT, (state >> 1) & 1,
            "battery_ok", "Battery", DATA_COND, state == 0x9 or state == 0xa, DATA_INT, int(state == 0xa),
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1
    return ret
