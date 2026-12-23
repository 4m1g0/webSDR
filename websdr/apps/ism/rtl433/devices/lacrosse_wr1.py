"""LaCrosse Technology View LTV-WR1 Multi Sensor.

Ported from rtl_433 src/devices/lacrosse_wr1.c (GPL-2.0-or-later), Copyright (C) 2020 Mike Bruski <michael.bruski@gmail.com>.

NRZ bits of 104 us.
    SYN:32h ID:24h ?:4b SEQ:3d ?:1b WSPD:12d WDIR:12d RAIN1:12d RAIN2:12d CHK:8h
CHK is CRC-8 poly 0x31 init 0x00 over 10 bytes following SYN.
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="lacrosse_wr1", name="LaCrosse Technology View LTV-WR1 Multi Sensor", modulation=FSK_PULSE_PCM,
        short_width=104, long_width=104, reset_limit=9600,
        fields=["model", "id", "seq", "flags", "wind_avg_km_h", "wind_dir_deg", "rain1", "rain2", "mic"])
def lacrosse_wr1_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xd2, 0xaa, 0x2d, 0xd4])
    n = bitbuffer.bits_per_row[0]
    if n < 120:
        decoder.logf(1, "lacrosse_wr1_decode", "Packet too short: %d bits", n)
        return DECODE_ABORT_LENGTH
    elif n > 156:
        decoder.logf(1, "lacrosse_wr1_decode", "Packet too long: %d bits", n)
        return DECODE_ABORT_LENGTH
    else:
        decoder.logf(1, "lacrosse_wr1_decode", "packet length: %d", n)
    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    if offset >= bitbuffer.bits_per_row[0]:
        decoder.log(1, "lacrosse_wr1_decode", "Sync word not found")
        return DECODE_ABORT_EARLY
    offset += len(preamble_pattern) * 8
    b = bytearray(12)
    bitbuffer.extract_bytes(0, offset, b, 11 * 8)
    chk = crc8(b, 11, 0x31, 0x00)
    if chk:
        decoder.log(1, "lacrosse_wr1_decode", "CRC failed!")
        return DECODE_FAIL_MIC
    id_ = (b[0] << 16) | (b[1] << 8) | b[2]
    flags = b[3] & 0xf1  # masks off seq bits
    seq = (b[3] & 0x0e) >> 1
    raw_wind = b[4] << 4 | ((b[5] & 0xf0) >> 4)
    direction = ((b[5] & 0x0f) << 8) | b[6]
    raw_rain1 = b[7] << 4 | ((b[8] & 0xf0) >> 4)
    raw_rain2 = ((b[8] & 0x0f) << 8) | b[9]
    speed_kmh = f32(raw_wind * f32(0.1))
    if speed_kmh < 0 or speed_kmh > 200 or direction < 0 or direction > 360:
        return DECODE_FAIL_SANITY
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "LaCrosse-WR1",
        "id", "Sensor ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "seq", "Sequence", DATA_INT, seq,
        "flags", "unknown", DATA_INT, flags,
        "wind_avg_km_h", "Wind speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed_kmh,
        "wind_dir_deg", "Wind direction", DATA_INT, direction,
        "rain1", "raw_rain1", DATA_FORMAT, "%03x", DATA_INT, raw_rain1,
        "rain2", "raw_rain2", DATA_FORMAT, "%03x", DATA_INT, raw_rain2,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
