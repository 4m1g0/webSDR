"""LaCrosse Technology View LTV-WSDTH01 Breeze Pro Wind Sensor.

Ported from rtl_433 src/devices/lacrosse_breezepro.c (GPL-2.0-or-later), Copyright (C) 2020 Mike Bruski <michael.bruski@gmail.com>.

FSK_PCM, NRZ bits of 106.842 us.
    SYNC:32h ID:24h ?:4b SEQ:3d ?:1b TEMP:12d HUM:12d WSPD:12d WDIR:12d CHK:8h END:32h
CHK is CRC-8 poly 0x31 init 0x00 over 10 bytes after sync.
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="lacrosse_breezepro", name="LaCrosse Technology View LTV-WSDTH01 Breeze Pro Wind Sensor",
        modulation=FSK_PULSE_PCM, short_width=107, long_width=107, reset_limit=5900,
        fields=["model", "id", "seq", "flags", "temperature_C", "humidity", "wind_avg_km_h", "wind_dir_deg", "mic"])
def lacrosse_breezepro_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xd2, 0xaa, 0x2d, 0xd4])
    if bitbuffer.bits_per_row[0] < 264:
        decoder.logf(1, "lacrosse_breezepro_decode", "Wrong packet length: %d", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_LENGTH
    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    if offset >= bitbuffer.bits_per_row[0]:
        decoder.log(1, "lacrosse_breezepro_decode", "Sync word not found")
        return DECODE_ABORT_EARLY
    offset += len(preamble_pattern) * 8
    b = bytearray(12)
    bitbuffer.extract_bytes(0, offset, b, 11 * 8)
    chk = crc8(b, 11, 0x31, 0x00)
    if chk:
        decoder.log(1, "lacrosse_breezepro_decode", "CRC failed!")
        return DECODE_FAIL_MIC
    decoder.log_bitbuffer(1, "lacrosse_breezepro_decode", bitbuffer, "")
    id_ = (b[0] << 16) | (b[1] << 8) | b[2]
    flags = b[3] & 0xf1  # masks off seq bits
    seq = (b[3] & 0x0e) >> 1
    raw_temp = b[4] << 4 | ((b[5] & 0xf0) >> 4)
    humidity = ((b[5] & 0x0f) << 8) | b[6]
    raw_speed = b[7] << 4 | ((b[8] & 0xf0) >> 4)
    direction = ((b[8] & 0x0f) << 8) | b[9]
    temp_c = f32((raw_temp - 400) * f32(0.1))
    speed_kmh = f32(raw_speed * f32(0.1))
    if (humidity < 0 or humidity > 100 or temp_c < -40 or temp_c > 70 or direction < 0 or direction > 360
            or speed_kmh < 0 or speed_kmh > 200):
        return DECODE_FAIL_SANITY
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "LaCrosse-BreezePro",
        "id", "Sensor ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "seq", "Sequence", DATA_FORMAT, "%01x", DATA_INT, seq,
        "flags", "unknown", DATA_INT, flags,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "wind_avg_km_h", "Wind speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed_kmh,
        "wind_dir_deg", "Wind direction", DATA_INT, direction,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
