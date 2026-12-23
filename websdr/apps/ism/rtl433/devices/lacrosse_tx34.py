"""LaCrosse TX34-IT rain gauge decoder.

Ported from rtl_433 src/devices/lacrosse_tx34.c (GPL-2.0-or-later), Copyright (C) 2021 Reynald Poittevin <reynald@poittevin.name>.

868.3 MHz FSK/PCM, bit duration 58 us. Frame: preamble 0xAA, sync 0x2dd4, then
MMMM DDDD | DDNW 0000 | GGGGGGGG | GGGGGGGG | CRC8 (poly 0x31 init 0x00). Model 5 = rain gauge.
"""
from ..bit_util import crc8, f32
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device

LACROSSE_TX34_ITMODEL = 5
LACROSSE_TX34_PAYLOAD_BITS = 40
LACROSSE_TX34_RAIN_FACTOR = f32(0.222)


@device(key="lacrosse_tx34", name="LaCrosse TX34-IT rain gauge", modulation=FSK_PULSE_PCM, short_width=58,
        long_width=58, reset_limit=4000,
        fields=["model", "id", "battery_ok", "newbattery", "rain_mm", "rain_raw", "mic"])
def lacrosse_tx34_callback(decoder, bitbuffer):
    # 20 bits preamble (shifted left): 1010b 0x2DD4
    preamble = bytes([0xa2, 0xdd, 0x40])
    events = 0
    for row in range(bitbuffer.num_rows):
        start_pos = bitbuffer.search(row, 0, preamble, 20) + 20
        if start_pos + LACROSSE_TX34_PAYLOAD_BITS > bitbuffer.bits_per_row[row]:
            continue  # preamble not found
        decoder.log(2, "lacrosse_tx34_callback", "LaCrosse IT frame detected")
        b = bytearray(6)
        bitbuffer.extract_bytes(row, start_pos, b, LACROSSE_TX34_PAYLOAD_BITS)
        r_crc = b[4]
        c_crc = crc8(b, 4, 0x31, 0x00)
        if r_crc != c_crc:
            decoder.logf(1, "lacrosse_tx34_callback", "LaCrosse IT frame bad CRC: calculated %02x, received %02x",
                         c_crc, r_crc)
            continue
        if ((b[0] & 0xF0) >> 4) != LACROSSE_TX34_ITMODEL:
            continue  # not a rain gauge...
        sensor_id = ((b[0] & 0x0F) << 2) | (b[1] >> 6)
        new_batt = (b[1] & 0x20) >> 5
        low_batt = (b[1] & 0x10) >> 4
        rain_tick = (b[2] << 8) | b[3]
        rain_mm = f32(rain_tick * LACROSSE_TX34_RAIN_FACTOR)
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "LaCrosse-TX34IT",
            "id", "", DATA_INT, sensor_id,
            "battery_ok", "Battery", DATA_INT, int(not low_batt),
            "newbattery", "New battery", DATA_INT, new_batt,
            "rain_mm", "Total rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
            "rain_raw", "Raw rain", DATA_INT, rain_tick,
            "mic", "Integrity", DATA_STRING, "CRC"))
        events += 1
    return events
