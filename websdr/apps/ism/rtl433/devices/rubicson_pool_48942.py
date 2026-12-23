"""Rubicson pool thermometer 48942 decoder.

Ported from rtl_433 src/devices/rubicson_pool_48942.c (GPL-2.0-or-later), Copyright (C) 2022 Robert Högberg.

OOK, fixed period PWM (0 = 240 us pulse + 480 us gap, 1 = 480 us pulse + 240 us gap); preamble, sync pulses, data sent
twice. 41 bits: CCCCRRRR RRRRRR10 BTTTTTTT TTTT0000 XXXXXXXX 0 (channel, random id, battery, temperature, CRC).
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="rubicson_pool_48942", name="Rubicson Pool Thermometer 48942", modulation=OOK_PULSE_PWM, short_width=280,
        long_width=480, reset_limit=6000, gap_limit=5000, sync_width=730,
        fields=["model", "channel", "id", "battery_ok", "temperature_C", "mic"])
def rubicson_pool_48942_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(2, 41)
    if row < 0 or bitbuffer.bits_per_row[row] != 41:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]
    bitbuffer.invert()  # b is a view: it sees the inverted data

    # validate some static bits
    if (b[3] & 0xF) or b[5]:
        return DECODE_ABORT_EARLY

    # reduce false positives
    if b[0] == 0 and b[2] == 0 and b[4] == 0:
        return DECODE_ABORT_EARLY

    if crc8(b, 4, 0x31, 0x00) != b[4]:
        return DECODE_FAIL_MIC

    channel = (b[0] >> 4) + 1
    random_id = (b[0] & 0x0F) << 6 | (b[1] & 0xFC) >> 2
    battery_low = b[2] >> 7
    temp_c = f32((((b[2] & 0x7F) << 4) | (b[3] >> 4)) - 1024) * f32(0.1)
    temp_c = f32(temp_c)

    decoder.log_bitbuffer(1, "rubicson_pool_48942_decode", bitbuffer, "")

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Rubicson-48942",
        "channel", "Channel", DATA_INT, channel,
        "id", "Random ID", DATA_INT, random_id,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
