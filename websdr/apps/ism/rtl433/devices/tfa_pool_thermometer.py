"""TFA pool temperature sensor (tested with TFA-Pool-thermometer 30.3160).

Ported from rtl_433 src/devices/tfa_pool_thermometer.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Data layout: CCCCIIII IIIITTTT TTTTTTTT DDBF (C: checksum, sum of nibbles - 1; I: id; T: temperature; D: channel;
B: battery; F: first transmission). Sends 10 24 bits frames.
"""
from ..bit_util import f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="tfa_pool_thermometer", name="TFA pool temperature sensor", modulation=OOK_PULSE_PPM, short_width=2000,
        long_width=4600, gap_limit=7800, reset_limit=10000,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "mic"])
def tfa_pool_thermometer_decode(decoder, bitbuffer):
    # require 7 of 10 repeats
    row = bitbuffer.find_repeated_row(7, 28)
    if row < 0:
        return DECODE_ABORT_EARLY  # no repeated row found
    if bitbuffer.bits_per_row[row] != 28:
        return DECODE_ABORT_LENGTH  # prevent false positives

    b = bitbuffer.bb[row]

    checksum_rx = (b[0] & 0xF0) >> 4
    checksum = ((b[0] & 0x0F) + (b[1] >> 4) + (b[1] & 0x0F) + (b[2] >> 4) + (b[2] & 0x0F) + (b[3] >> 4) - 1)

    if checksum_rx != (checksum & 0x0F):
        decoder.log_bitrow(2, "tfa_pool_thermometer_decode", b, bitbuffer.bits_per_row[row],
                           "checksum fail (%02x)" % (checksum & 0xFFFFFFFF))
        return DECODE_FAIL_MIC

    device_ = ((b[0] & 0x0F) << 4) | ((b[1] & 0xF0) >> 4)
    temp_raw = ((b[1] & 0x0F) << 8) | b[2]
    temp_f = f32((temp_raw - 4096 if temp_raw > 2048 else temp_raw) * f32(0.1))
    channel = (b[3] & 0xC0) >> 6
    battery = (b[3] & 0x20) >> 5

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "TFA-Pool",
        "id", "Id", DATA_INT, device_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, battery,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_f,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
