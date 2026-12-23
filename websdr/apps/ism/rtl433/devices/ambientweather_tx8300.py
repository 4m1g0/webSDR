"""Ambient Weather TX-8300 (also sold as TFA 30.3211.02).

Ported from rtl_433 src/devices/ambientweather_tx8300.c (GPL-2.0-or-later), Copyright (C) 2018 ionum-projekte and Roger.

1970us pulse with variable gap (bit 1: 3888 us gap, bit 0: 1936 us gap). 74 bit (2 bit preamble and 72 bit data):
the first 4 bytes are data, the second 4 bytes the same data inverted, the last byte is a checksum.

    HHHHhhhh ??CCNIII IIIITTTT ttttuuuu
"""
from ..bit_util import f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


def tx8300_chk(b):
    x = 0
    y = 0
    for i in range(4):
        x = (x + (b[i] & 0xF) + ((b[i] & 0xF0) >> 4)) & 0xFFFF
        y = (y + (b[i] & 0x5) + ((b[i] & 0x50) >> 4)) & 0xFFFF
    c0 = (~(x & 0xF)) & 0xF
    c1 = (~(y & 0xF)) & 0xF
    return (c0 << 4 | c1) & 0xFF


@device(key="ambientweather_tx8300", name="Ambient Weather TX-8300 Temperature/Humidity Sensor",
        modulation=OOK_PULSE_PPM, short_width=2000, long_width=4000, gap_limit=6500, reset_limit=8000,
        fields=["model", "id", "channel", "battery", "temperature_C", "humidity", "mic"])
def ambientweather_tx8300_callback(decoder, bitbuffer):
    b = bytearray(9)

    # length check
    if bitbuffer.bits_per_row[0] != 74:
        decoder.logf(2, "ambientweather_tx8300_callback", "AmbientWeather-TX8300: wrong size (%u bits)",
                     bitbuffer.bits_per_row[0])
        return DECODE_ABORT_LENGTH

    # dropping 2 bit preamble
    bitbuffer.extract_bytes(0, 2, b, 72)

    # flip inverted bytes
    b[4] ^= 0xff
    b[5] ^= 0xff
    b[6] ^= 0xff
    b[7] ^= 0xff

    # restore first MSB
    b[0] = (b[0] & 0x7f) | (b[4] & 0x80)
    decoder.logf(2, "ambientweather_tx8300_callback", "H: %02x, F:%02x", b[0], b[1] & 0xc0)

    # check bit-wise parity
    if b[0] != b[4] or b[1] != b[5] or b[2] != b[6] or b[3] != b[7]:
        return DECODE_FAIL_MIC

    # verify checksum
    if tx8300_chk(b) ^ b[8]:
        return DECODE_FAIL_MIC

    temp = f32(f32((b[2] & 0x0f) * 10 + ((b[3] & 0xf0) >> 4)) + f32((b[3] & 0x0f) * f32(0.1)))
    channel = (b[1] & 0x30) >> 4
    battery_low = (b[1] & 0xc0) >> 6  # bit mapping unknown
    minus = (b[1] & 0x08) >> 3
    humidity = ((b[0] & 0xf0) >> 4) * 10 + (b[0] & 0x0f)
    sensor_id = ((b[1] & 0x07) << 4) | ((b[2] & 0xf0) >> 4)
    temp_c = temp * -1 if minus == 1 else temp
    if ((b[0] & 0xf0) >> 4) > 9 or (b[0] & 0x0f) > 9:  # invalid humidity
        humidity = -1

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "AmbientWeather-TX8300",
        "id", "", DATA_INT, sensor_id,
        "channel", "", DATA_INT, channel,
        "battery", "Battery", DATA_INT, battery_low,  # mapping unknown
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_COND, humidity >= 0, DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "MIC", DATA_STRING, "CHECKSUM"))
    return 1
