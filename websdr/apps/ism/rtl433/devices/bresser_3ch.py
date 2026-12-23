"""Bresser Thermo-/Hygro-Sensor 3CH (also Renkforce DM-7511), V1 and V0 formats.

Ported from rtl_433 src/devices/bresser_3ch.c (GPL-2.0-or-later), Copyright (C) 2015 Christian W. Zuckschwerdt <zany@triq.net>.
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PPM, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="bresser_3ch", name="Bresser Thermo-/Hygro-Sensor 3CH", modulation=OOK_PULSE_PWM, short_width=250,
        long_width=500, sync_width=750, gap_limit=625, reset_limit=1250,
        fields=["model", "id", "channel", "battery_ok", "temperature_F", "humidity", "mic"])
def bresser_3ch_decode(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(3, 40)
    if r < 0 or bitbuffer.bits_per_row[r] > 42:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[r]
    for i in range(5):
        b[i] = ~b[i] & 0xFF

    if ((b[0] + b[1] + b[2] + b[3] - b[4]) & 0xFF) != 0:
        decoder.log(1, "bresser_3ch_decode", "checksum error")
        return DECODE_FAIL_MIC

    id_ = b[0]
    battery_low = (b[1] & 0x80) >> 7
    channel = (b[1] & 0x30) >> 4

    temp_raw = ((b[1] & 0x0F) << 8) + b[2]
    # 12 bits allows for values -90.0 F - 319.6 F (-67 C - 159 C)
    temp_f = f32((temp_raw - 900) * f32(0.1))

    humidity = b[3]

    if channel == 0 or humidity > 100 or temp_f < -20.0 or temp_f > 160.0:
        decoder.log(1, "bresser_3ch_decode", "data error")
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Bresser-3CH",
        "id", "Id", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_F", "Temperature", DATA_FORMAT, "%.2f F", DATA_DOUBLE, temp_f,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


@device(key="bresser_3ch_v0", name="Bresser Thermo-/Hygro-Sensor 3CH, V0 format", modulation=OOK_PULSE_PPM,
        short_width=990, long_width=1980, gap_limit=3000, reset_limit=6000, tolerance=300, disabled=1,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity"])
def bresser_3ch_v0_decode(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(2, 52)
    if r < 0 or bitbuffer.bits_per_row[r] != 52:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[r]

    # Separator and zero tail
    if (b[3] >> 4) != 0xf or (b[4] & 0x0f) or b[5] or (b[6] & 0xf0):
        return DECODE_FAIL_SANITY

    id_ = b[0]
    flags = b[1] >> 4
    channel = ((flags >> 3) & 1) | (((flags >> 2) & 1) << 1)
    battery_low = flags & 1
    temp_raw = s16((((b[1] & 0x0f) << 8) | b[2]) << 4) >> 4  # sign-extend
    humidity = ((b[3] & 0x0f) << 4) | (b[4] >> 4)

    # Reject all 0 and all 1 ids, channel 0 and invalid humidity
    if id_ == 0x00 or id_ == 0xff or channel == 0 or humidity > 100:
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Bresser-3CHv0",
        "id", "Id", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, f32(temp_raw * f32(0.1)),
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity))
    return 1
