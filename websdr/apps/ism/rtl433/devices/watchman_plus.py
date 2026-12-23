"""Kingspan/Watchman Plus (Niveau) oil tank monitor, older PWM probe sensor.

Ported from rtl_433 src/devices/watchman_plus.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.
"""
from ..bit_util import reverse32
from ..bitbuffer import bitrow_get_bit
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

# 13 bit fixed preamble
PREAMBLE_PATTERN = bytes([0xff, 0xf0])


@device(key="watchman_plus", name="Kingspan/Watchman Plus (Niveau) oil tank monitor", modulation=OOK_PULSE_PWM,
        short_width=3299, long_width=4107, reset_limit=5000,
        fields=["model", "id", "level", "battery_ok"])
def watchman_plus_decode(decoder, bitbuffer):
    row = 0
    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[row] < 13 + 40:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]
    row_len = bitbuffer.bits_per_row[row]

    id_ = 0
    level = 0
    battery_low = 0
    found = 0
    search_start = 0
    while search_start + 13 + 40 <= row_len:
        match = bitbuffer.search(row, search_start, PREAMBLE_PATTERN, 13)
        if match + 13 + 40 > row_len:
            break
        pos = match + 13
        search_start = match + 1

        stuff_ok = 1

        id_raw = 0
        for i in range(3):
            for j in range(8):
                id_raw = (id_raw << 1) | bitrow_get_bit(b, pos)
                pos += 1
            if i < 2:
                s0 = bitrow_get_bit(b, pos)
                s1 = bitrow_get_bit(b, pos + 1)
                pos += 2
                stuff_ok &= int(s0 == 1 and s1 == 0)

        s0 = bitrow_get_bit(b, pos)
        s1 = bitrow_get_bit(b, pos + 1)
        pos += 2
        stuff_ok &= int(s0 == 1 and s1 == 0)

        lvl = 0
        for j in range(4):
            lvl |= bitrow_get_bit(b, pos) << j
            pos += 1

        pos += 3  # unknown bits, not decoded

        batt_low = bitrow_get_bit(b, pos)
        pos += 1

        s2 = bitrow_get_bit(b, pos)
        s3 = bitrow_get_bit(b, pos + 1)
        pos += 2
        stuff_ok &= int(s2 == 1 and s3 == 0)

        if not stuff_ok or lvl > 10:
            continue

        id_rev = reverse32((id_raw << 8) & 0xFFFFFFFF) & 0xffffff
        id_val = 0
        for n in range(7, -1, -1):
            digit = (id_rev >> (n * 3)) & 0x7
            id_val = id_val * 10 + digit

        id_ = id_val
        level = lvl
        battery_low = batt_low
        found = 1
        break

    if not found:
        return DECODE_FAIL_SANITY

    level_str = chr(ord('0') + level) if level <= 9 else 'F'
    id_str = "%08d" % id_

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Watchman-Plus",
        "id", "", DATA_STRING, id_str,
        "level", "Level", DATA_STRING, level_str,
        "battery_ok", "Battery", DATA_INT, int(not battery_low)))
    return 1
