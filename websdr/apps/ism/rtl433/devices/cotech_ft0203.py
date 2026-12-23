"""Cotech FT0203 / 18-3676 anemometer (disabled by default: no real IQ capture exists to verify it).

Ported from rtl_433 src/devices/cotech_ft0203.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

OOK Manchester, 72 bit payload: SYNC:8h ID:11d BATT:1b ?:1b DIR_MSB:1b GUST_MSB:1b AVG_MSB:1b AVG:8d GUST:8d DIR:8d
CONST:16h CRC:8h (CRC-8 poly 0x31 init 0xc0).
"""
from ..bit_util import crc8
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_SANITY,
                         OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device

COTECH_FT0203_NUM_BYTES = 9


@device(key="cotech_ft0203", name="Cotech FT0203/18-3676 anemometer", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=500, long_width=0, reset_limit=1200, disabled=1,
        fields=["model", "id", "battery_ok", "wind_dir_deg", "wind_avg_m_s", "wind_max_m_s", "mic"])
def cotech_ft0203_decode(decoder, bitbuffer):
    for row in range(bitbuffer.num_rows):
        row_bits = bitbuffer.bits_per_row[row]
        b = bytearray(COTECH_FT0203_NUM_BYTES)
        pos = 0
        while pos + COTECH_FT0203_NUM_BYTES * 8 <= row_bits:
            bitbuffer.extract_bytes(row, pos, b, COTECH_FT0203_NUM_BYTES * 8)
            pos += 1
            if b[0] != 0x14 or b[6] != 0xff or b[7] != 0xff:
                continue
            if crc8(b, COTECH_FT0203_NUM_BYTES, 0x31, 0xc0) != 0:
                continue

            id_ = (b[1] << 3) | (b[2] >> 5)
            battery_ok = (b[2] >> 4) & 0x1
            dir_msb = (b[2] >> 2) & 0x1
            gust_msb = (b[2] >> 1) & 0x1
            avg_msb = b[2] & 0x1
            avg_raw = (avg_msb << 8) | b[3]
            gust_raw = (gust_msb << 8) | b[4]
            dir_deg = (dir_msb << 8) | b[5]

            decoder.output_data(data_make(
                "model", "", DATA_STRING, "Cotech-FT0203",
                "id", "ID", DATA_INT, id_,
                "battery_ok", "Battery", DATA_INT, battery_ok,
                "wind_dir_deg", "Wind direction", DATA_INT, dir_deg,
                "wind_avg_m_s", "Wind", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, avg_raw * 0.1,
                "wind_max_m_s", "Gust", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, gust_raw * 0.1,
                "mic", "Integrity", DATA_STRING, "CRC"))
            return 1
    return DECODE_FAIL_SANITY
