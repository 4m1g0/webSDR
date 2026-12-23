"""LaCrosse Technology View TX22U-IT temperature, humidity, wind speed/direction and rain sensor (FSK and OOK variants).

Ported from rtl_433 src/devices/lacrosse_tx22uit.c (GPL-2.0-or-later), Copyright (C) 2020 Caz Yokoyama.

Data bits are FSK_PCM encoded, 116 us. Checksum is CRC-8 poly 0x31 init 0x00 over all bytes following the sync word.
Message: ID(1), FLAGS(1), N*quartets(2*N), CRC(1), END(1). Quartet types: 0 temperature (BCD, +400), 1 humidity (BCD),
2 rain (counter, 0.518 mm), 3 wind (direction nibble x 22.5, speed 0.1 km/h), 4 wind gust.
Test messages:
    {152} aa aa 2d d4 a2 a5 05 72 10 58 20 00 38 00 40 00 fc 00 00
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device

_FIELDS = ["model", "id", "flags", "temperature_C", "humidity", "rain_mm", "wind_avg_km_h", "wind_gust_km_h",
           "wind_dir_deg", "mic"]


def decode_3bcd(b, p):
    return ((b[p] & 0x0f) * 100) + ((b[p + 1] >> 4) * 10) + (b[p + 1] & 0x0f)


def decode_3nybble(b, p):
    return ((b[p] & 0x0f) << 8) | b[p + 1]


def lacrosse_tx22uit_decode(decoder, bitbuffer):
    # A leading 0xaa distinguishes this from the LaCrosse LTV-R1/R3/W1 family (lacrosse_r1.c)
    preamble_pattern = bytes([0xaa, 0xaa, 0x2d, 0xd4])
    raw_temp = -1
    humidity = -1
    raw_speed = -1
    direction = -1
    rain_mm = -1.0
    wind_gust_kmh = -1.0
    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    if offset >= bitbuffer.bits_per_row[0]:
        decoder.log(1, "lacrosse_tx22uit_decode", "Sync word not found")
        return DECODE_ABORT_EARLY
    offset += len(preamble_pattern) * 8
    size = bitbuffer.bits_per_row[0] - offset
    if size > 64 * 8:
        size = 64 * 8
    b = bytearray(65)
    bitbuffer.extract_bytes(0, offset, b, size)
    size //= 8
    # Message: ID(1), FLAGS(1), N*quartets(2*N), CRC(1), END(1); CRC is over ID+FLAGS+N*quartets (2+2*N bytes)
    # A genuine packet is either a full 5-quartet packet or a 1-3 quartet packet; 4 quartets is not documented.
    quartets = 0
    for n in range(5, 0, -1):
        if n == 4:
            continue
        data_len = 2 + 2 * n
        if data_len + 2 <= size and crc8(b, data_len, 0x31, 0x00) == b[data_len]:
            quartets = n
            break
    if not quartets:
        return DECODE_FAIL_MIC
    size = 2 + 2 * quartets + 2
    if decoder.verbose:
        decoder.log_bitbuffer(1, "lacrosse_tx22uit_decode", bitbuffer, "")
    p = 0
    id_ = b[p]
    p += 1
    flags = b[p]
    p += 1
    recognized_quartets = 0
    while p < size - 2:
        t = b[p] >> 4
        if t == 0:
            raw_temp = decode_3bcd(b, p)
            recognized_quartets += 1
        elif t == 1:
            humidity = decode_3bcd(b, p)
            recognized_quartets += 1
        elif t == 2:
            rain_mm = 0.5180 * decode_3nybble(b, p)
            recognized_quartets += 1
        elif t == 3:
            direction = int((b[p] & 0x0f) * 22.5)
            raw_speed = b[p + 1]
            recognized_quartets += 1
        elif t == 4:
            wind_gust_kmh = decode_3nybble(b, p) * 0.1
            recognized_quartets += 1
        p += 2
    # a decode where none of the quartet types is recognized is a coincidental CRC match
    if recognized_quartets == 0:
        decoder.log(2, "lacrosse_tx22uit_decode", "no recognized quartet types")
        return DECODE_FAIL_SANITY
    temp_c = f32((raw_temp - 400) * f32(0.1))
    speed_kmh = f32(raw_speed * f32(0.1))
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "LaCrosse-TX22UIT",
        "id", "Sensor ID", DATA_FORMAT, "%02x", DATA_INT, id_,
        "flags", "Flags", DATA_FORMAT, "%02x", DATA_INT, flags,
        "temperature_C", "Temperature", DATA_COND, -40.0 < temp_c <= 70.0, DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_COND, 0 < humidity <= 100, DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "rain_mm", "Rainfall", DATA_COND, 0.0 <= rain_mm <= (0xfff * 0.5180), DATA_FORMAT, "%.2f mm", DATA_DOUBLE, rain_mm,
        "wind_avg_km_h", "Wind speed", DATA_COND, 0.0 <= speed_kmh <= 200.0, DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed_kmh,
        "wind_gust_km_h", "Wind gust", DATA_COND, 0.0 <= wind_gust_kmh <= 200.0, DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, wind_gust_kmh,
        "wind_dir_deg", "Wind direction", DATA_COND, 0 <= direction <= 360, DATA_INT, direction,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="lacrosse_tx22uit", name="LaCrosse Technology TX22U-IT", modulation=FSK_PULSE_PCM, short_width=116,
        long_width=116, reset_limit=5900, fields=_FIELDS)
def lacrosse_tx22uit_fsk_decode(decoder, bitbuffer):
    return lacrosse_tx22uit_decode(decoder, bitbuffer)


@device(key="lacrosse_tx22uit_ook", name="LaCrosse Technology TX22U-IT (OOK)", modulation=OOK_PULSE_PCM,
        short_width=120, long_width=120, reset_limit=5000, fields=_FIELDS)
def lacrosse_tx22uit_ook_decode(decoder, bitbuffer):
    bitbuffer.invert()
    return lacrosse_tx22uit_decode(decoder, bitbuffer)
