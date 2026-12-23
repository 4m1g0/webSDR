"""Solight TE44 temperature sensor.

Ported from rtl_433 src/devices/solight_te44.c (GPL-2.0-or-later), Copyright (C) 2017 Miroslav Oujesky.
"""
from ..bit_util import crc8, f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="solight_te44", name="Solight TE44/TE66, EMOS E0107T, NX-6876-917", modulation=OOK_PULSE_PPM,
        short_width=972, long_width=1932, gap_limit=3000, reset_limit=6000, priority=5,
        fields=["model", "id", "channel", "temperature_C", "mic"])
def solight_te44_decode(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(3, 36)
    if r < 0:
        return DECODE_ABORT_EARLY

    b = bitbuffer.bb[r]

    if bitbuffer.bits_per_row[r] != 37:
        return DECODE_ABORT_LENGTH

    if (b[3] & 0xf0) != 0xf0:
        return DECODE_ABORT_EARLY  # const not 1111

    # CRC check
    tmp = bytearray(5)
    tmp[0] = b[0]
    tmp[1] = b[1]
    tmp[2] = b[2]
    tmp[3] = b[3] & 0xf0
    tmp[4] = ((b[3] & 0x0f) << 4) | ((b[4] & 0xf0) >> 4)

    if crc8(tmp, 5, 0x31, 0x6c):
        return DECODE_FAIL_MIC

    id_ = b[0]
    channel = (b[1] & 0x30) >> 4
    temp_raw = s16((b[1] << 12) | (b[2] << 4))  # sign-extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Solight-TE44",
        "id", "Id", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel + 1,
        "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
