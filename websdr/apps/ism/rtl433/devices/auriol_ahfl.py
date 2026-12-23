"""Lidl Auriol AHFL 433B2 IPX4 temperature/humidity sensor.

Ported from rtl_433 src/devices/auriol_ahfl.c (GPL-2.0-or-later), Copyright (C) 2021 Benjamin Larsson.

42 bit message ``II [BXCC]T TT HH FS [SS--]``: id, battery, tx-button, channel, 12 bit temperature, humidity (7 bits),
fixed nibble 0x4, 6 bit nibble sum.
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="auriol_ahfl", name="Auriol AHFL temperature/humidity sensor", modulation=OOK_PULSE_PPM, short_width=2100,
        long_width=4150, sync_width=0,  # No sync bit used
        gap_limit=4248, reset_limit=9150,
        fields=["model", "id", "channel", "battery_ok", "button", "temperature_C", "humidity", "mic"])
def auriol_ahfl_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(2, 42)
    if row < 0:
        return DECODE_ABORT_EARLY  # no repeated row found
    if bitbuffer.bits_per_row[row] != 42:
        return DECODE_ABORT_LENGTH
    b = bitbuffer.bb[row]

    # Check fixed message values
    if (b[4] & 0xF0) != 0x40 or (b[3] & 0x1) != 0x0:
        return DECODE_FAIL_SANITY

    # calculate nibble sum
    nibble_sum = ((b[0] & 0xF) + (b[0] >> 4) + (b[1] & 0xF) + (b[1] >> 4) + (b[2] & 0xF) + (b[2] >> 4)
                  + (b[3] & 0xF) + (b[3] >> 4) + (b[4] >> 4))
    checksum = ((b[4] & 0xF) << 2) | ((b[5] & 0xC0) >> 6)
    # check 6 bits of nibble sum
    if (nibble_sum & 0x3F) != checksum:
        return DECODE_FAIL_MIC

    id_ = b[0]
    battery_ok = b[1] >> 7
    channel = (b[1] & 0x30) >> 4
    tx_button = (b[1] & 0x40) >> 6
    temp_raw = s16(((b[1] & 0x0f) << 12) | (b[2] << 4))  # uses sign extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))
    humidity = b[3] >> 1

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Auriol-AHFL",
        "id", "", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel + 1,
        "battery_ok", "Battery", DATA_INT, battery_ok,
        "button", "Button", DATA_INT, tx_button,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%d %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
