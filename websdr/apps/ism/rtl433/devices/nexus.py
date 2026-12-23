"""Nexus temperature and optional humidity sensor protocol.

Ported from rtl_433 src/devices/nexus.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Also FreeTec (Pearl) NC-7345, infactory/FreeTec NX-3980, Solight TE82S, TFA 30.3209.02 and the Rossmann XS1043 sensors.
36 bits, repeated, PPM (pulse ~500 us, gap ~1000 us = 0, ~2000 us = 1, sync gap ~4000 us).
Nibbles: [id0] [id1] [flags] [temp0] [temp1] [temp2] [const] [humi0] [humi1]
"""
from ..bit_util import crc8, f32, s16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="nexus", name="Nexus, FreeTec NC-7345, NX-3980, Solight TE82S, TFA 30.3209 temperature/humidity sensor",
        modulation=OOK_PULSE_PPM, short_width=1000, long_width=2000, gap_limit=3000, reset_limit=5000, priority=10,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "test"])
def nexus_decode(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(3, 36)
    if r < 0:
        return DECODE_ABORT_EARLY
    b = bitbuffer.bb[r]
    # we expect 36 bits but there might be a trailing 0 bit
    if bitbuffer.bits_per_row[r] > 37:
        return DECODE_ABORT_LENGTH
    if (b[3] & 0xf0) != 0xf0:
        return DECODE_ABORT_EARLY  # const not 1111
    # Reduce false positives.
    if (b[0] == 0 and b[2] == 0 and b[3] == 0) or (b[0] == 0xff and b[2] == 0xff and b[3] == 0xff):
        return DECODE_ABORT_EARLY
    if (b[1] & 0x30) == 0x30:
        return DECODE_ABORT_EARLY  # channel not 1-3

    # Reject Rubicson/Solight-TE44/EMOS E0107T family frames (8-bit CRC poly 0x31, init 0x6c in the last byte)
    crc_in = bytes([b[0], b[1], b[2], b[3] & 0xf0, ((b[3] & 0x0f) << 4) | ((b[4] & 0xf0) >> 4)])
    if crc8(crc_in, 5, 0x31, 0x6c) == 0:
        decoder.log(2, "nexus_decode", "matches Solight-TE44/Rubicson CRC, rejecting")
        return DECODE_FAIL_SANITY

    id_ = b[0]
    battery = b[1] & 0x80
    testmode = b[1] & 0x40
    channel = ((b[1] & 0x30) >> 4) + 1
    temp_raw = s16((b[1] << 12) | (b[2] << 4))  # sign-extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))
    humidity = ((b[3] & 0x0F) << 4) | (b[4] >> 4)

    if humidity != 0x00 and humidity > 100:
        decoder.logf(2, "nexus_decode", "implausible humidity: %u %%", humidity)
        return DECODE_FAIL_SANITY

    if humidity == 0x00:  # Thermo
        data = data_make(
            "model", "", DATA_STRING, "Nexus-T",
            "id", "House Code", DATA_INT, id_,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, int(bool(battery)),
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "test", "Test?", DATA_COND, testmode, DATA_INT, int(bool(testmode)))
    else:  # Thermo/Hygro
        data = data_make(
            "model", "", DATA_STRING, "Nexus-TH",
            "id", "House Code", DATA_INT, id_,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, int(bool(battery)),
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "test", "Test?", DATA_COND, testmode, DATA_INT, int(bool(testmode)))
    decoder.output_data(data)
    return 1


@device(key="nexus_sauna", name="Nexus, CRX, Prego sauna temperature sensor", modulation=OOK_PULSE_PPM,
        short_width=1000, long_width=2000, gap_limit=3000, reset_limit=5000, priority=10,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "test"])
def nexus_sauna_decode(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(3, 36)
    if r < 0:
        return DECODE_ABORT_EARLY
    b = bitbuffer.bb[r]
    if bitbuffer.bits_per_row[r] > 37:
        return DECODE_ABORT_LENGTH
    if (b[1] & 0xf) != 0xf:
        return DECODE_ABORT_EARLY  # const not 1111
    if b[0] == 0 or (b[4] & 0x10) != 0x10 or (b[0] == 0xff and b[2] == 0xff and b[3] == 0xff):
        return DECODE_ABORT_EARLY
    if (b[1] & 0x30) != 0x30:
        return DECODE_ABORT_EARLY  # channel not 4

    id_ = b[0]
    battery = b[1] & 0x80
    testmode = b[1] & 0x40
    channel = ((b[1] & 0x30) >> 4) + 1  # always 0x3 = CH4
    temp_raw = s16((b[2] << 8) | b[3])
    temp_c = f32(temp_raw * f32(0.1))
    data = data_make(
        "model", "", DATA_STRING, "Nexus-Sauna",
        "id", "House Code", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(bool(battery)),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "test", "Test?", DATA_COND, testmode, DATA_INT, int(bool(testmode)))
    decoder.output_data(data)
    return 1
