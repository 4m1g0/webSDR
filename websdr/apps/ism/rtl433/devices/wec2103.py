"""WEC-2103 temperature/humidity sensor.

Ported from rtl_433 src/devices/wec2103.c (GPL-2.0-or-later), Copyright (C) 2022 Tobias Thurnreiter.
"""
from ..bit_util import crc4, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="wec2103", name="WEC-2103 temperature/humidity sensor", modulation=OOK_PULSE_PPM, short_width=1900,
        long_width=3800, gap_limit=4400, reset_limit=9400,
        fields=["model", "id", "channel", "battery_ok", "button", "temperature_F", "humidity", "flags", "mic"])
def wec2103_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 6 or bitbuffer.bits_per_row[2] != 42:
        return DECODE_ABORT_LENGTH

    b = bytearray(5)
    bitbuffer.extract_bytes(3, 0, b, 40)

    crc_received = b[1] >> 4
    b[1] = (b[1] & 0x0F) | ((b[4] & 0x0f) << 4)
    crc_calculated = crc4(b, len(b) - 1, 3, 0) ^ (b[4] >> 4)
    if crc_calculated != crc_received:
        decoder.logf(0, "wec2103_decode", "CRC check failed (0x%X != 0x%X)", crc_calculated, crc_received)
        return DECODE_FAIL_MIC

    temp_raw = (b[2] << 4) | ((b[3] & 0xf0) >> 4)
    device_id = b[0]
    channel = b[4] & 0x0f
    flags = b[1] & 0xf
    temp_f = f32((temp_raw - 900) * f32(0.1))
    humidity = ((b[3] & 0x0f) * 10) + ((b[4] & 0xf0) >> 4)
    button = (b[1] & 0x08) >> 3
    battery_low = (b[1] & 0x04) >> 3

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "WEC-2103",
        "id", "ID", DATA_INT, device_id,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "button", "Button", DATA_INT, button,
        "temperature_F", "Temperature", DATA_FORMAT, "%.2f F", DATA_DOUBLE, temp_f,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "flags", "Flags", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
