"""LaCrosse Technology View LTV-R1, LTV-R3 Rainfall Gauge, LTV-W1/W2 Wind Sensor and TFA View Rainfall Gauge 30.3802.02.

Ported from rtl_433 src/devices/lacrosse_r1.c (GPL-2.0-or-later), Copyright (C) 2020 Mike Bruski <michael.bruski@gmail.com>.

NRZ bits of 104 us. Checksum is CRC-8 poly 0x31 init 0x00 over 7 (10 for R3) bytes following SYNC.
Rain zero value is `00aa00` with byte order HH??LL (whitened).
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="lacrosse_r1", name="LaCrosse Technology View LTV-R1, LTV-R3 Rainfall Gauge, LTV-W1/W2 Wind Sensor",
        modulation=FSK_PULSE_PCM, short_width=104, long_width=104, reset_limit=9600,
        fields=["model", "id", "battery_ok", "startup", "seq", "flags", "rain_mm", "rain2_mm", "wind_avg_km_h", "mic"])
def lacrosse_r1_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xd2, 0xaa, 0x2d, 0xd4])
    if bitbuffer.num_rows > 1:
        decoder.logf(1, "lacrosse_r1_decode", "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_FAIL_SANITY
    msg_len = bitbuffer.bits_per_row[0]
    if msg_len < 170:  # allows shorter preamble for LTV-R3 (>200) and TFA 30.3802.02 (on 868MHz around 177)
        decoder.logf(1, "lacrosse_r1_decode", "Packet too short: %d bits", msg_len)
        return DECODE_ABORT_LENGTH
    elif msg_len > 272:
        decoder.logf(1, "lacrosse_r1_decode", "Packet too long: %d bits", msg_len)
        return DECODE_ABORT_LENGTH
    else:
        decoder.logf(1, "lacrosse_r1_decode", "packet length: %d", msg_len)
    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    if offset >= msg_len:
        decoder.log(1, "lacrosse_r1_decode", "Sync word not found")
        return DECODE_ABORT_EARLY
    offset += len(preamble_pattern) * 8
    b = bytearray(21)
    bitbuffer.extract_bytes(0, offset, b, 20 * 8)
    rev = 1
    chk = crc8(b, 11, 0x31, 0x00)
    if (chk == 0 and b[4] == 0xaa and b[5] == 0xaa and b[6] == 0xaa and (b[8] & 0x0f) == 0x0a and b[9] == 0xaa):
        rev = 9  # LTV-W1/W2
    elif chk == 0 and b[10] != 0:
        rev = 3  # LTV-R3 and TFA 30.3802.02
    else:
        chk = crc8(b, 8, 0x31, 0x00)
        if b[10] != 0 or chk != 0:  # make sure this really is a LTV-R1 and not just a CRC collision
            decoder.log(1, "lacrosse_r1_decode", "CRC failed!")
            return DECODE_FAIL_MIC
    decoder.log_bitrow(1, "lacrosse_r1_decode", b, bitbuffer.bits_per_row[0] - offset, "")
    id_ = (b[0] << 16) | (b[1] << 8) | b[2]
    flags = b[3] & 0x31  # masks off known bits
    batt_low = (b[3] & 0x80) >> 7
    startup = (b[3] & 0x40) >> 6
    seq = (b[3] & 0x0e) >> 1
    raw_rain1 = ((b[5] ^ 0xaa) << 16) | (b[4] << 8) | b[6]
    raw_rain2 = ((b[8] ^ 0xaa) << 16) | (b[7] << 8) | b[9]  # only LTV-R3
    raw_wind = (b[7] << 4) | (b[8] >> 4)  # only LTV-W1/W2
    # Seems rain is 0.25mm per tip, not sure what rain2 is
    rain_mm = f32(raw_rain1 * f32(0.25))
    rain2_mm = f32(raw_rain2 * f32(0.25))
    wspeed_kmh = f32(raw_wind * f32(0.1))
    decoder.output_data(data_make(
        "model", "", DATA_COND, rev == 1, DATA_STRING, "LaCrosse-R1",
        "model", "", DATA_COND, rev == 3, DATA_STRING, "LaCrosse-R3",
        "model", "", DATA_COND, rev == 9, DATA_STRING, "LaCrosse-W1",
        "id", "Sensor ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not batt_low),
        "startup", "Startup", DATA_COND, startup, DATA_INT, startup,
        "seq", "Sequence", DATA_INT, seq,
        "flags", "Unknown", DATA_COND, flags, DATA_INT, flags,
        "rain_mm", "Total Rain", DATA_COND, rev != 9, DATA_FORMAT, "%.2f mm", DATA_DOUBLE, rain_mm,
        "rain2_mm", "Total Rain2", DATA_COND, rev == 3, DATA_FORMAT, "%.2f mm", DATA_DOUBLE, rain2_mm,
        "wind_avg_km_h", "Wind Speed", DATA_COND, rev == 9, DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, wspeed_kmh,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
