"""Ambient Weather F007TH, TFA 30.3208.02, SwitchDocLabs F016TH temperature sensor.

Ported from rtl_433 src/devices/ambient_weather.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, lfsr_digest8
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


def ambient_weather_decode(decoder, bitbuffer, row, bitpos):
    b = bytearray(6)
    bitbuffer.extract_bytes(row, bitpos, b, 6 * 8)

    expected = b[5]
    calculated = lfsr_digest8(b, 5, 0x98, 0x3e) ^ 0x64
    if expected != calculated:
        decoder.log_bitrow(1, "ambient_weather_decode", b, 48,
                           "Checksum error, expected: %02x calculated: %02x" % (expected, calculated))
        return DECODE_FAIL_MIC

    device_id = b[1]
    battery_low = (b[2] & 0x80) != 0  # if not zero, battery is low
    channel = ((b[2] & 0x70) >> 4) + 1
    temp_raw = ((b[2] & 0x0f) << 8) | b[3]
    temp_f = f32((temp_raw - 400) * f32(0.1))
    humidity = b[4]

    # Sanity checks to reduce false positives and other bad data
    if humidity > 100:
        decoder.log_bitrow(1, "ambient_weather_decode", b, 48, "Humidity failed sanity check 0x%02x" % humidity)
        return DECODE_FAIL_SANITY
    if temp_f < -40.0 or temp_f >= 344.0:
        decoder.log_bitrow(1, "ambient_weather_decode", b, 48, "Temperature failed sanity check 0x%03x" % temp_raw)
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Ambientweather-F007TH",
        "id", "House Code", DATA_INT, device_id,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp_f,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="ambient_weather", name="Ambient Weather F007TH, TFA 30.3208.02, SwitchDocLabs F016TH temperature sensor",
        modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=500, long_width=0, reset_limit=2400,
        fields=["model", "id", "channel", "battery_ok", "temperature_F", "humidity", "mic"])
def ambient_weather_callback(decoder, bitbuffer):
    # three repeats without gap; full preamble is 0x00145 (the last bits might not be fixed, e.g. 0x00146)
    # and on decoding also 0xffd45
    preamble_pattern = bytes([0x01, 0x45])  # 12 bits
    preamble_inverted = bytes([0xfd, 0x45])  # 12 bits
    ret = 0
    for row in range(bitbuffer.num_rows):
        bitpos = 0
        # Find a preamble with enough bits after it that it could be a complete packet
        while True:
            bitpos = bitbuffer.search(row, bitpos, preamble_pattern, 12)
            if bitpos + 8 + 6 * 8 > bitbuffer.bits_per_row[row]:
                break
            ret = ambient_weather_decode(decoder, bitbuffer, row, bitpos + 8)
            if ret > 0:
                return ret  # for now, break after first successful message
            bitpos += 16

        bitpos = 0
        while True:
            bitpos = bitbuffer.search(row, bitpos, preamble_inverted, 12)
            if bitpos + 8 + 6 * 8 > bitbuffer.bits_per_row[row]:
                break
            ret = ambient_weather_decode(decoder, bitbuffer, row, bitpos + 8)
            if ret > 0:
                return ret
            bitpos += 15
    return ret
