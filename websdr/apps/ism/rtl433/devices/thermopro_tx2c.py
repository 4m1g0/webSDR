"""ThermoPro TX-2C Outdoor Thermometer, also ThermoPro TX-2B.

Ported from rtl_433 src/devices/thermopro_tx2c.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, s16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="thermopro_tx2c", name="ThermoPro TX-2C, TX-2B Thermometer and Humidity sensor",
        modulation=OOK_PULSE_PPM, short_width=1958, long_width=3825,
        gap_limit=7000,  # long gap varies up to 3920 us between units, packet gap is 8550 us
        reset_limit=8643, disabled=1,  # default disabled because there is no checksum
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "button"])
def thermopro_tx2c_decode(decoder, bitbuffer):
    # Compare first four bytes of rows that have 45 or 36 bits.
    row = bitbuffer.find_repeated_row(4, 36)
    if row < 0:
        return DECODE_ABORT_EARLY
    b = bitbuffer.bb[row]

    if bitbuffer.bits_per_row[row] > 45:
        return DECODE_ABORT_LENGTH

    # No need to decode/extract values for simple test
    if (not b[0] and not b[1] and not b[2] and not b[3]) or (b[0] == 0xff and b[1] == 0xff and b[2] == 0xff
                                                              and b[3] == 0xff):
        decoder.log(2, "thermopro_tx2c_decode", "DECODE_FAIL_SANITY data all 0x00 or 0xFF")
        return DECODE_FAIL_SANITY

    # check existing 12 bit 0 trailer
    if (b[4] & 0x0F) != 0x00 or b[5] != 0x00:
        return DECODE_FAIL_SANITY

    id_ = ((b[0] & 0xF) << 4) | (b[1] >> 4)
    battery = (b[1] & 0x08) >> 3
    button = (b[1] & 0x04) >> 2
    channel = (b[1] & 0x03) + 1
    temp_raw = s16((b[2] << 8) | b[3])  # uses sign-extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))
    humidity = ((b[3] & 0xF) << 4) | (b[4] >> 4)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Thermopro-TX2C",
        "id", "Id", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_COND, humidity != 0x0a, DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "button", "Button", DATA_INT, button))
    return 1
