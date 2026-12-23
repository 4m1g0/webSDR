"""TFA Drop Rain Gauge 30.3233.01.

Ported from rtl_433 src/devices/tfa_drop_30.3233.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, lfsr_digest8_reflect
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

TFA_DROP_BITLEN = 66
TFA_DROP_STARTBYTE = 0x3  # Inverted already
TFA_DROP_MINREPEATS = 2


@device(key="tfa_drop_303233", name="TFA Drop Rain Gauge 30.3233.01", modulation=OOK_PULSE_PWM, short_width=255,
        long_width=510, gap_limit=1300, reset_limit=2500, sync_width=750,
        fields=["model", "id", "battery_ok", "rain_mm", "mic"])
def tfa_drop_303233_decode(decoder, bitbuffer):
    bitbuffer.invert()

    row_index = bitbuffer.find_repeated_row(TFA_DROP_MINREPEATS, TFA_DROP_BITLEN)
    if row_index < 0 or bitbuffer.bits_per_row[row_index] > TFA_DROP_BITLEN + 16:
        return DECODE_ABORT_LENGTH

    row_data = bitbuffer.bb[row_index]

    # Reject rows that don't start with the correct start byte.
    if (row_data[0] & 0xf0) != (TFA_DROP_STARTBYTE << 4):
        return DECODE_ABORT_EARLY

    # Validate checksum
    observed_checksum = row_data[7]
    computed_checksum = lfsr_digest8_reflect(row_data, 7, 0x31, 0xf4)
    if observed_checksum != computed_checksum:
        return DECODE_FAIL_MIC

    # Mask first nibble in row_data[0] it is a constant message prefix.
    sensor_id = ((row_data[0] & 0x0f) << 16) | (row_data[1] << 8) | row_data[2]

    rain_counter = ((row_data[6] << 8) | row_data[4]) & 0xFFFF
    rain_counter = (rain_counter + 10) & 0xFFFF  # wrapping intentional

    rain_mm = f32(rain_counter * f32(0.254))

    battery_low = (row_data[3] & 0x80) >> 7

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "TFA-Drop",
        "id", "", DATA_FORMAT, "%5x", DATA_INT, sensor_id,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "rain_mm", "Rain total", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
