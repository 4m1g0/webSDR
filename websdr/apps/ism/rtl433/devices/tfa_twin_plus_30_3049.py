"""TFA-Twin-Plus-30.3049, Conrad KW9010, Ea2 BL999.

Ported from rtl_433 src/devices/tfa_twin_plus_30.3049.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, reverse8
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="tfa_twin_plus_303049", name="TFA-Twin-Plus-30.3049, Conrad KW9010, Ea2 BL999", modulation=OOK_PULSE_PPM,
        short_width=2000, long_width=4000, gap_limit=6000, reset_limit=10000,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "mic"])
def tfa_twin_plus_303049_callback(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(2, 36)
    if row < 0:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[row] != 36:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]

    if not (b[0] or b[1] or b[2] or b[3] or b[4]):  # exclude all zeros
        return DECODE_ABORT_EARLY

    # reverse bit order
    rb = [reverse8(b[0]), reverse8(b[1]), reverse8(b[2]), reverse8(b[3]), reverse8(b[4])]

    sum_nibbles = ((rb[0] >> 4) + (rb[0] & 0xF) + (rb[1] >> 4) + (rb[1] & 0xF) + (rb[2] >> 4) + (rb[2] & 0xF)
                   + (rb[3] >> 4) + (rb[3] & 0xF))

    checksum = rb[4] & 0x0F  # just make sure the 10th nibble does not contain junk
    if checksum != (sum_nibbles & 0xF):
        return DECODE_FAIL_MIC  # wrong checksum

    # IIIICCII B???TTTT TTTTTSSS HHHHHHH1 XXXX
    negative_sign = b[2] & 7
    temp = ((rb[2] & 0x1F) << 4) | (rb[1] >> 4)
    humidity = (rb[3] & 0x7F) - 28
    sensor_id = (rb[0] & 0x0F) | ((rb[0] & 0xC0) >> 2)
    battery_low = b[1] >> 7
    channel = (b[0] >> 2) & 3

    temp_c = f32((-((1 << 9) - temp) if negative_sign else temp) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "TFA-TwinPlus",
        "id", "Id", DATA_INT, sensor_id,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
