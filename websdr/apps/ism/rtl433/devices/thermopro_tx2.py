"""ThermoPro TX2 sensor protocol (the Prologue protocol with the battery low flag inverted).

Ported from rtl_433 src/devices/thermopro_tx2.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import s16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="thermopro_tx2", name="ThermoPro-TX2 temperature sensor", modulation=OOK_PULSE_PPM, short_width=2000,
        long_width=4000, gap_limit=7000, reset_limit=10000, disabled=1,
        priority=10,  # Alecto collision, if Alecto checksum is correct it's not Prologue/ThermoPro-TX2
        fields=["model", "subtype", "id", "channel", "battery_ok", "temperature_C", "humidity", "button"])
def thermopro_tx2_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] <= 8 and bitbuffer.bits_per_row[0] != 0:
        return DECODE_ABORT_EARLY  # Alecto/Auriol-v2 has 8 sync bits, reduce false positive

    r = bitbuffer.find_repeated_row(4, 36)  # only 3 repeats will give false positives for Alecto/Auriol-v2
    if r < 0:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[r] > 37:  # we expect 36 bits but there might be a trailing 0 bit
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[r]

    if (b[0] & 0xF0) != 0x90 and (b[0] & 0xF0) != 0x50:
        return DECODE_FAIL_SANITY

    # Prologue/ThermoPro-TX2 sensor
    type_ = b[0] >> 4
    id_ = ((b[0] & 0x0F) << 4) | ((b[1] & 0xF0) >> 4)
    battery = b[1] & 0x08
    button = (b[1] & 0x04) >> 2
    channel = (b[1] & 0x03) + 1
    temp_raw = s16((b[2] << 8) | (b[3] & 0xF0))  # uses sign-extend
    temp_raw = temp_raw >> 4
    humidity = ((b[3] & 0x0F) << 4) | (b[4] >> 4)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Thermopro-TX2",
        "subtype", "", DATA_INT, type_,
        "id", "", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery),
        "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_raw * 0.1,
        "humidity", "Humidity", DATA_COND, humidity != 0xcc, DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "button", "Button", DATA_INT, button))
    return 1
