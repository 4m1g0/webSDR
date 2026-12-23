"""Biltema-Rain sensor (disabled by default: lack of samples).

Ported from rtl_433 src/devices/bt_rain.c (GPL-2.0-or-later), Copyright (C) 2017 Timopen, cleanup by Benjamin Larsson.
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device

NUM_BITS = 36  # Actually 37 bits for all but last transmission which is 36 bits


@device(key="bt_rain", name="Biltema rain gauge", modulation=OOK_PULSE_PPM, short_width=1940, long_width=3900,
        gap_limit=4100, reset_limit=8800, disabled=1,
        fields=["model", "id", "channel", "battery_ok", "transmit", "temperature_C", "rain_rate_mm_h", "button"])
def bt_rain_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(4, NUM_BITS)
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] != NUM_BITS and bitbuffer.bits_per_row[row] != NUM_BITS + 1:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]
    if b[0] == 0xff and b[1] == 0xff and b[2] == 0xff and b[3] == 0xff:
        return DECODE_FAIL_SANITY  # prevent false positive checksum

    id_ = b[0]
    battery = b[1] >> 7
    channel = ((b[1] & 0x30) >> 4) + 1  # either this or the rain top bits could be wrong
    button = (b[1] & 0x08) >> 3
    temp_raw = s16(((b[1] & 0x07) << 13) | (b[2] << 5))  # uses sign extend
    temp_c = f32((temp_raw >> 5) * f32(0.1))
    rain = ((b[1] & 0x07) << 4) | b[3]  # either b[1] or the channel above bould be wrong
    rest = rain % 25
    if rest % 2:
        rain += (rest // 2) * 2048
    else:
        rain += ((rest + 1) // 2) * 2048 + 12 * 2048
    rainrate = f32(rain * f32(0.052))  # 19.23mm per tip

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Biltema-Rain",
        "id", "ID", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery),
        "transmit", "Transmit", DATA_STRING, "MANUAL" if button else "AUTO",  # TODO: delete this
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "rain_rate_mm_h", "Rain per hour", DATA_FORMAT, "%.2f mm/h", DATA_DOUBLE, rainrate,
        "button", "Button", DATA_INT, button))
    return 1
