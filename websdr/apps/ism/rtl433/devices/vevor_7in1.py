"""Vevor Wireless Weather Station 7-in-1 (YT60231 868 MHz EU, YT60234 915 MHz US; Fujian Youtong Industries).

Ported from rtl_433 src/devices/vevor_7in1.c (GPL-2.0-or-later), Copyright (C) 2024 Bruno OCTAU (ProfBoc75).

Preamble AA AA AA CA CA 54, then:

    AA KC II II BF TT TT HH 0W WW GG 0D DD RR RR UU LL LL xx SS yy

Multi-byte values are transmitted with an offset of one applied to each byte independently.
"""
from ..bit_util import add_bytes, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

VEVOR_MESSAGE_BITLEN = 264


@device(key="vevor_7in1", name="Vevor Wireless Weather Station 7-in-1", modulation=FSK_PULSE_PCM, short_width=87,
        long_width=87, reset_limit=9000,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "wind_avg_km_h", "wind_max_km_h",
                "rain_mm", "wind_dir_deg", "uvi", "light_lux", "mic"])
def vevor_7in1_decode(decoder, bitbuffer):
    # preamble is ....aaaaaaaaaacaca54
    preamble_pattern = b"\xaa\xaa\xca\xca\x54"

    # Only single row to be analyzed with expected 2 repeats inside the data.
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    ret = 0
    pos = 0
    while True:
        pos = bitbuffer.search(0, pos, preamble_pattern, len(preamble_pattern) * 8)
        if pos + VEVOR_MESSAGE_BITLEN > bitbuffer.bits_per_row[0]:
            break
        if pos >= bitbuffer.bits_per_row[0]:
            decoder.log(2, "vevor_7in1_decode", "Preamble not found")
            ret = DECODE_ABORT_EARLY
            continue

        decoder.logf(2, "vevor_7in1_decode", "Found Vevor preamble pos: %d", pos)
        pos += len(preamble_pattern) * 8

        # we expect at least 21 bytes
        if pos + 21 * 8 > bitbuffer.bits_per_row[0]:
            decoder.log(2, "vevor_7in1_decode", "Length check fail")
            ret = DECODE_ABORT_LENGTH
            continue

        b = bytearray(21)
        bitbuffer.extract_bytes(0, pos, b, 21 * 8)

        # verify checksum
        if (add_bytes(b, 19) & 0xff) != b[19]:
            decoder.log(2, "vevor_7in1_decode", "Checksum fail")
            ret = DECODE_FAIL_MIC
            continue

        # Verify the second TX counter, including the uint8_t wrap from 0xff to 0x00.
        if b[20] != ((b[18] + 1) & 0xFF):
            decoder.logf(2, "vevor_7in1_decode", "TX counter mismatch: %02x -> %02x", b[18], b[20])
            ret = DECODE_FAIL_MIC
            continue

        # uint8_t conversion wraps 0x00 to 0xff.
        for i in (8, 9, 11, 12, 13, 14, 16, 17):
            b[i] = (b[i] - 1) & 0xFF

        channel = b[1] & 0x0f
        id_ = (b[2] << 8) | b[3]
        battery_low = (b[4] & 0x80) >> 7

        if b[0] == 0xAA and b[1] == 0:
            temp_raw = (b[5] << 8) | b[6]
            temp_c = f32((temp_raw - 500) * f32(0.1))
            humidity = b[7]
            wind_raw = (b[8] << 8) | b[9]
            speed_kmh = f32(wind_raw / f32(8.333))  # wind_raw / 30.0f for m/s
            gust_raw = b[10]
            gust_kmh = f32(gust_raw / f32(1.25))  # gust_raw / 4.5f for m/s
            direction_deg = ((b[11] & 0x0f) << 8) | b[12]
            rain_raw = (b[13] << 8) | b[14]
            rain_mm = f32(rain_raw * f32(0.233))
            uv_index = (b[15] & 0x1f) - 1
            light_lux = (b[16] << 8) | b[17]
            lux_multi = (light_lux & 0x8000) >> 15
            if lux_multi == 1:
                light_lux = (light_lux & 0x7fff) * 10

            decoder.output_data(data_make(
                "model", "", DATA_STRING, "Vevor-7in1",
                "id", "", DATA_FORMAT, "%04x", DATA_INT, id_,
                "channel", "Channel", DATA_INT, channel,
                "battery_ok", "Battery_OK", DATA_INT, int(not battery_low),
                "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
                "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
                "wind_avg_km_h", "Wind avg speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed_kmh,
                "wind_max_km_h", "Wind max speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, gust_kmh,
                "wind_dir_deg", "Wind Direction", DATA_INT, direction_deg,
                "rain_mm", "Total rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
                "uvi", "UV Index", DATA_FORMAT, "%.0f", DATA_DOUBLE, float(uv_index),
                "light_lux", "Lux", DATA_FORMAT, "%u", DATA_INT, light_lux,
                "mic", "Integrity", DATA_STRING, "CHECKSUM"))
            return 1

        pos += VEVOR_MESSAGE_BITLEN

    return ret
