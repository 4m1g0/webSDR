"""WT450 wireless weather sensors protocol (WT260H, WT405H).

Ported from rtl_433 src/devices/wt450.c (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark,
Copyright (C) 2015 Ladislav Foldyna.
"""
from ..bit_util import f32, xor_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_DMC)
from ..output import data_make
from ..registry import device


@device(key="wt450", name="WT450, WT260H, WT405H", modulation=OOK_PULSE_DMC, short_width=976, long_width=1952,
        reset_limit=18000, tolerance=100,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "seq"])
def wt450_callback(decoder, bitbuffer):
    fn = "wt450_callback"
    b = bitbuffer.bb[0]

    if bitbuffer.bits_per_row[0] != 36:
        decoder.logf(1, fn, "wrong size of bit per row %d", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_LENGTH

    if b[0] >> 4 != 0xC:
        decoder.log_bitbuffer(1, fn, bitbuffer, "wrong preamble")
        return DECODE_ABORT_EARLY

    parity = xor_bytes(b, 5) & 0xFF
    parity ^= (parity >> 4)
    parity ^= (parity >> 2)
    parity &= 0x3

    if parity:
        decoder.log_bitbuffer(1, fn, bitbuffer, "wrong parity (%x)" % parity)
        return DECODE_FAIL_MIC

    house_code = b[0] & 0xF
    channel = (b[1] >> 6) + 1
    battery_low = b[1] & 0x8
    humidity = ((b[1] & 0x7) << 4) | (b[2] >> 4)
    temp_whole = ((b[2] << 4) | (b[3] >> 4)) & 0xFF
    temp_fraction = b[3] & 0xF
    temp = f32(f32(temp_whole - 50.0) + f32(temp_fraction / 16.0))
    seq = b[4] >> 6

    if humidity > 100:
        decoder.logf(1, fn, "implausible humidity: %u %%", humidity)
        return DECODE_FAIL_SANITY
    if temp < -35.0 or temp > 75.0:
        decoder.logf(1, fn, "implausible temperature: %.2f C", temp)
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "WT450-TH",
        "id", "House Code", DATA_INT, house_code,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "seq", "Sequence", DATA_INT, seq))
    return 1
