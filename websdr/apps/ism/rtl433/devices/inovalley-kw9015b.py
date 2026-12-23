"""Inovalley kw9015b rain and Temperature weather station (also TFA-Dostmann rain-sensor 30.3161).

Ported from rtl_433 src/devices/inovalley-kw9015b.c (GPL-2.0-or-later), Copyright (C) 2015 Alexandre Coffignal.

Data layout:
    IIII??RR BRRPtttt TTTTTTTT rrrrrrrr CCCC
"""
from ..bit_util import f32, reverse8, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="kw9015b", name="Inovalley kw9015b, TFA Dostmann 30.3161 (Rain and temperature sensor)",
        modulation=OOK_PULSE_PPM, short_width=2000, long_width=4000, gap_limit=4800, reset_limit=10000, disabled=1,
        fields=["model", "id", "battery_ok", "temperature_C", "rain", "rain_mm"])
def kw9015b_callback(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(3, 36)
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] > 36:
        return DECODE_ABORT_LENGTH
    b = bitbuffer.bb[row]
    device_ = reverse8(b[0]) & 0x0f
    temp_raw = s16((reverse8(b[2]) << 8) | (reverse8(b[1]) & 0xf0))  # sign-extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))
    rain = ((reverse8(b[0]) & 0xc0) << 4) | ((reverse8(b[1]) & 0x06) << 7) | reverse8(b[3])
    chksum = ((reverse8(b[0]) >> 4) + (reverse8(b[0]) & 0x0f) + (reverse8(b[1]) >> 4) + (reverse8(b[1]) & 0x0f)
              + (reverse8(b[2]) >> 4) + (reverse8(b[2]) & 0x0f) + (reverse8(b[3]) >> 4) + (reverse8(b[3]) & 0x0f))
    battery_low = b[1] >> 7
    if (chksum & 0x0f) != (reverse8(b[4]) & 0x0f):
        return DECODE_FAIL_MIC
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Inovalley-kw9015b",
        "id", "", DATA_INT, device_,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "rain", "Rain Count", DATA_INT, rain,  # TODO: remove this
        "rain_mm", "Rain total", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, f32(rain * f32(0.45))))
    return 1
