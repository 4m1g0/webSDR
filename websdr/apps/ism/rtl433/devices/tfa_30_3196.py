"""TFA Dostmann 30.3196 T/H outdoor sensor.

Ported from rtl_433 src/devices/tfa_30_3196.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, lfsr_digest16
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_SANITY, FSK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="tfa_303196", name="TFA Dostmann 30.3196 T/H outdoor sensor", modulation=FSK_PULSE_MANCHESTER_ZEROBIT,
        short_width=245, long_width=0, tolerance=60, reset_limit=22000,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "mic"])
def tfa_303196_callback(decoder, bitbuffer):
    preamble_pattern = bytes([0x55, 0x56])  # 12 bit preamble + 4 bit data
    databits = BitBuffer()

    row = bitbuffer.find_repeated_row(2, 48 * 2 + 12)  # expected are 4 rows, require 2
    if row < 0:
        return DECODE_ABORT_EARLY

    start_pos = bitbuffer.search(row, 0, preamble_pattern, 16)
    start_pos += 12  # skip preamble

    if bitbuffer.bits_per_row[row] - start_pos < 48 * 2:
        return DECODE_ABORT_LENGTH  # short buffer or preamble not found

    bitbuffer.manchester_decode(row, start_pos, databits, 48)

    if databits.bits_per_row[0] < 48:
        return DECODE_ABORT_LENGTH  # payload malformed MC

    b = databits.bb[0]

    if b[0] != 0xa8:
        return DECODE_FAIL_SANITY

    digest = (b[4] << 8) | b[5]
    chk = lfsr_digest16(b, 4, 0x8810, 0x22d0) ^ digest

    channel = (b[1] >> 4) + 1
    temp_raw = ((b[1] & 0x0F) << 8) | b[2]
    temp_c = f32((temp_raw - 400) * f32(0.1))
    battery_low = b[3] >> 7
    humidity = b[3] & 0x7F

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "TFA-303196",
        "id", "", DATA_INT, chk,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "missing"))
    return 1
