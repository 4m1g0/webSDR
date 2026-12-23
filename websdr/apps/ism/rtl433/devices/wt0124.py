"""WT0124 Pool Thermometer decoder.

Ported from rtl_433 src/devices/wt0124.c (GPL-2.0-or-later), Copyright (C) 2018 Benjamin Larsson.
"""
from ..bit_util import add_bytes, f32, xor_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="wt1024", name="WT0124 Pool Thermometer", modulation=OOK_PULSE_PWM, short_width=680, long_width=1850,
        reset_limit=30000, gap_limit=4000, sync_width=10000,
        fields=["model", "id", "channel", "temperature_C", "mic"])
def wt1024_callback(decoder, bitbuffer):
    if bitbuffer.bits_per_row[1] != 49:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[1]

    if b[0] >> 4 != 0x5:
        return DECODE_ABORT_EARLY

    if xor_bytes(b, 4) != b[4]:
        return DECODE_FAIL_MIC

    sum_ = add_bytes(b, 4) & 0xFFFF
    sum_ = (sum_ + (sum_ >> 8)) & 0xFFFF
    sum_ = (sum_ + b[4]) & 0xFFFF
    sum_ &= 0xFF
    if sum_ != b[5]:
        return DECODE_FAIL_MIC

    sensor_rid = (b[0] & 0x0F) << 4 | (b[1] & 0x0F)
    temp_c = f32(((((b[1] & 0xF) << 8) | b[2]) - 0x990) * f32(0.1))
    channel = (b[3] >> 4) & 0x3

    decoder.log_bitbuffer(1, "wt1024_callback", bitbuffer, "")

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "WT0124-Pool",
        "id", "Random ID", DATA_INT, sensor_rid,
        "channel", "Channel", DATA_INT, channel,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
