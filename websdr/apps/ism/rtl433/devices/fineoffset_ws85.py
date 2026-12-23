"""Fine Offset Electronics WS85 weather station (also sold by EcoWitt).

Ported from rtl_433 src/devices/fineoffset_ws85.c (GPL-2.0-or-later), Copyright (C) 2022 Christian W. Zuckschwerdt
<zany@triq.net>, protocol description by @davidefa; copy of fineoffset_ws90.c with changes for the WS85 by John Pochmara
<john@zoiedog.com>.

Preamble is aaaa aaaa aaaa, sync word is 2dd4. Packet layout (32 bytes):

    YY II II II BB FF UU WW DD GG UU UU RS UU UU R1 R2 SS UU UU UU UU UU UU UU ZZ XX AA
"""
from ..bit_util import add_bytes, crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="fineoffset_ws85", name="Fine Offset Electronics WS85 weather station", modulation=FSK_PULSE_PCM,
        short_width=58, long_width=58, reset_limit=4000,  # 3000 is not enough when supercap is equal 0
        fields=["model", "id", "battery_ok", "battery_pct", "battery_mV", "wind_dir_deg", "wind_avg_m_s",
                "wind_max_m_s", "flags", "unknown", "rain_mm", "rain_start", "supercap_V", "firmware", "data", "mic"])
def fineoffset_ws85_decode(decoder, bitbuffer):
    fn = "fineoffset_ws85_decode"
    preamble = bytes([0xaa, 0xaa, 0x2d, 0xd4])  # 32 bit, part of preamble and sync word
    b = bytearray(32)

    # Validate package, WS85 nominal size is 345 bit periods
    if bitbuffer.bits_per_row[0] < 168 or bitbuffer.bits_per_row[0] > 500:
        decoder.log_bitbuffer(2, fn, bitbuffer, "abort length")
        return DECODE_ABORT_LENGTH

    # Find a data package and extract data buffer
    bit_offset = bitbuffer.search(0, 0, preamble, 32) + 32
    if bit_offset + len(b) * 8 > bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        decoder.log_bitbuffer(2, fn, bitbuffer, "short package at %u (%u)" % (bit_offset, bitbuffer.bits_per_row[0]))
        return DECODE_ABORT_LENGTH

    # Extract package data
    bitbuffer.extract_bytes(0, bit_offset, b, len(b) * 8)

    if b[0] != 0x85:  # Check for family code 0x85
        return DECODE_ABORT_EARLY

    decoder.logf(1, fn, "WS85 detected, buffer is %u bits length", bitbuffer.bits_per_row[0])

    # Verify checksum and CRC
    crc = crc8(b, 26, 0x31, 0x00)
    chk = add_bytes(b, 27) & 0xFF
    if crc != b[26] or chk != b[27]:
        decoder.logf(1, fn, "Checksum error: CRC=%02x (Expected=%02x) CHK=%02x (Expected=%02x)",
                     crc, b[26], chk, b[27])
        return DECODE_FAIL_MIC

    id_ = (b[1] << 16) | (b[2] << 8) | b[3]
    battery_mv = b[4] * 20  # mV
    flags = b[5]  # to find the wind msb
    wind_avg = ((b[5] & 0x10) << 4) | b[7]
    wind_dir = ((b[5] & 0x20) << 3) | b[8]
    wind_max = ((b[5] & 0x40) << 2) | b[9]
    rain_start = (b[12] & 0x10) >> 4
    rain_raw = (b[15] << 8) | b[16]  # Extract the 16-bit raw value
    supercap_v = b[17] & 0x3f
    firmware = b[25]

    battery_ok = 0
    if battery_mv > 2400:
        battery_ok = 1

    battery_lvl = 0 if battery_mv < 1400 else (battery_mv - 1400) // 16  # 1.4V-3.0V is 0-100
    if battery_lvl > 100:
        battery_lvl = 100

    # b[15] b[16] is rain_raw, b[17] is supercap_V
    extra = "%02x%02x---%02x%02x%02x%02x%02x%02x%02x---%02x" % (
        b[13], b[14], b[18], b[19], b[20], b[21], b[22], b[23], b[24], b[28])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Fineoffset-WS85",
        "id", "ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, battery_ok,  # 0-6 bars
        "battery_pct", "Battery level", DATA_INT, battery_lvl,  # 0-100%
        "battery_mV", "Battery Voltage", DATA_FORMAT, "%d mV", DATA_INT, battery_mv,
        "wind_dir_deg", "Wind direction", DATA_COND, wind_dir != 0x1ff, DATA_INT, wind_dir,
        "wind_avg_m_s", "Wind speed", DATA_COND, wind_avg != 0x1ff, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE,
        f32(wind_avg * f32(0.1)),
        "wind_max_m_s", "Gust speed", DATA_COND, wind_max != 0x1ff, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE,
        f32(wind_max * f32(0.1)),
        "flags", "Flags", DATA_FORMAT, "%02x", DATA_INT, flags,
        "rain_mm", "Total Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, f32(rain_raw * f32(0.1)),
        "rain_start", "Rain Start", DATA_INT, rain_start,
        "supercap_V", "Supercap Voltage", DATA_COND, supercap_v != 0xff, DATA_FORMAT, "%.1f V", DATA_DOUBLE,
        f32(supercap_v * f32(0.1)),
        "firmware", "Firmware Version", DATA_INT, firmware,
        "data", "Extra Data", DATA_STRING, extra,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
