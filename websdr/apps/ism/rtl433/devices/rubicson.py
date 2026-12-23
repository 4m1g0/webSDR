"""Rubicson or InFactory PT-310 temperature sensor.

Ported from rtl_433 src/devices/rubicson.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Also older TFA 30.3197 sensors, ZX-7382-675 / ZX-7614-675 (inFactory FWS-325.pro) and InFactory PT-310 pool temperature
sensor (37 or 38 bit packets). 12 packets of 36 bits PPM modulated data, 9 nibbles:
[id0] [id1] [bat|unk1|chan1|chan2] [temp0] [temp1] [temp2] [0xf] [crc1] [crc2]; CRC-8 poly 0x31 init 0x6c.
"""
from ..bit_util import crc8, f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="rubicson", name="Rubicson, TFA 30.3197 or InFactory PT-310 Temperature Sensor", modulation=OOK_PULSE_PPM,
        short_width=1000, long_width=2000, gap_limit=3000, reset_limit=4800,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "mic"])
def rubicson_callback(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(3, 36)
    if r < 0:
        return DECODE_ABORT_EARLY

    b = bitbuffer.bb[r]

    # Infactory devices report 38 (or for last repetition) 37 bits
    if bitbuffer.bits_per_row[r] < 36 or bitbuffer.bits_per_row[r] > 38:
        return DECODE_ABORT_LENGTH

    if (b[3] & 0xf0) != 0xf0:
        return DECODE_ABORT_EARLY  # const not 1111

    # CRC check
    tmp = bytes([b[0],  # Byte 0 is nibble 0 and 1
                 b[1],  # Byte 1 is nibble 2 and 3
                 b[2],  # Byte 2 is nibble 4 and 5
                 b[3] & 0xf0,  # Byte 3 is nibble 6 and 0-padding
                 (b[3] & 0x0f) << 4 | (b[4] & 0xf0) >> 4])  # CRC is nibble 7 and 8

    chk = crc8(tmp, 5, 0x31, 0x6c)
    if chk:
        return DECODE_FAIL_MIC

    id_ = b[0]
    battery = b[1] & 0x80
    channel = ((b[1] & 0x30) >> 4) + 1
    temp_raw = s16((b[1] << 12) | (b[2] << 4))  # sign-extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Rubicson-Temperature",
        "id", "House Code", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(bool(battery)),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
