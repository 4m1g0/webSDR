"""Maverick ET-73.

Ported from rtl_433 src/devices/maverick_et73.c (GPL-2.0-or-later), Copyright (C) 2018 Benjamin Larsson.

Layout: II 11 12 22 XX XX (I = random id, 1/2 = 12 bit temperature of sensor 1/2, X = unknown).
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="maverick_et73", name="Maverick ET73", modulation=OOK_PULSE_PPM, short_width=1050, long_width=2050,
        gap_limit=2200, reset_limit=4400,  # 4050 us nominal packet gap
        fields=["model", "id", "temperature_1_C", "temperature_2_C"])
def maverick_et73_decode(decoder, bitbuffer):
    # The device transmits many rows, let's check for 3 matching.
    row = bitbuffer.find_repeated_row(3, 48)
    if row < 0:
        return DECODE_ABORT_EARLY

    bytes_ = bitbuffer.bb[row]
    if ((not bytes_[0] and not bytes_[1] and not bytes_[2] and not bytes_[3])
            or (bytes_[0] == 0xFF and bytes_[1] == 0xFF and bytes_[2] == 0xFF and bytes_[3] == 0xFF)):
        return DECODE_ABORT_EARLY  # reduce false positives

    if bitbuffer.bits_per_row[row] != 48:
        return DECODE_ABORT_LENGTH

    device_ = bytes_[0]

    decoder.log_bitrow(1, "maverick_et73_decode", bytes_, 48, "")

    # Repack the nibbles to form a 12-bit field representing the 2's-complement temperatures,
    # then right shift by 4 to sign-extend the 12-bit field to a 16-bit integer for float conversion
    temp1_raw = s16((bytes_[1] << 8) | (bytes_[2] & 0xf0))  # uses sign-extend
    temp1_c = f32((temp1_raw >> 4) * f32(0.1))
    temp2_raw = s16(((bytes_[2] & 0x0f) << 12) | (bytes_[3] << 4))  # uses sign-extend
    temp2_c = f32((temp2_raw >> 4) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Maverick-ET73",
        "id", "Random Id", DATA_INT, device_,
        "temperature_1_C", "Temperature 1", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp1_c,
        "temperature_2_C", "Temperature 2", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp2_c))
    return 1
