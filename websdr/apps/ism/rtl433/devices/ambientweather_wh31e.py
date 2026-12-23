"""Ambient Weather WH31E, EcoWitt WH40, EcoWitt WN20, EcoWitt WS68 protocol.

Ported from rtl_433 src/devices/ambientweather_wh31e.c (GPL-2.0-or-later), Copyright (C) 2018 Christian W. Zuckschwerdt
<zany@triq.net>, based on protocol analysis by James Cuff and Michele Clamp, EcoWitt WH40 analysis by Helmut Bachmann,
Ecowitt WS68 analysis by Tolip Wen improved by Bruno Octau, EcoWitt WH31B analysis by Michael Turk, EcoWitt WN20
analysis by Ryan Romanchuk.

915 MHz FSK PCM Thermo-Hygrometer Sensor (Ambient Weather and EcoWitt are rebranded Fine Offset products).
56 us bit length, a preamble of 48 bit flips (0xaaaaaaaaaaaa) and a 0x2dd4 sync-word. WH31E/WH31B (type 0x30/0x37):
``YY II CT TT HH XX AA`` (type, id, channel+battery+10 bit temperature (x10, offset 400), humidity, CRC-8, SUM-8),
radio controlled clock (0x52), WH40 rain gauge (0x40), WN20 rain gauge (0x20) and WS68 anemometer (0x68).
"""
from ..bit_util import add_bytes, crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="ambientweather_wh31e",
        name="Ambient Weather WH31E Thermo-Hygrometer Sensor, EcoWitt WH40/WN20 rain gauge, WS68 weather station",
        modulation=FSK_PULSE_PCM, short_width=56, long_width=56, reset_limit=1500, gap_limit=1800,
        fields=["model", "id", "channel", "battery_ok", "battery_V", "battery_pct", "temperature_C", "humidity",
                "rain_mm", "uvi", "light_lux", "wind_avg_m_s", "wind_max_m_s", "wind_dir_deg", "data",
                "radio_clock", "mic"])
def ambientweather_whx_decode(decoder, bitbuffer):
    fn = "ambientweather_whx_decode"
    events = 0
    wh31e_type_code = 0x30  # 48
    wh31b_type_code = 0x37  # 55
    preamble = bytes([0xaa, 0x2d, 0xd4])  # (partial) preamble and sync word

    for row in range(bitbuffer.num_rows):
        b = bytearray(18)  # actually only 6/9/17.5 bytes
        # Validate message and reject it as fast as possible : check for preamble
        start_pos = bitbuffer.search(row, 0, preamble, 24)
        # no preamble detected, move to the next row
        if start_pos == bitbuffer.bits_per_row[row]:
            continue  # DECODE_ABORT_EARLY
        decoder.logf(1, fn, "WH31E/WH31B/WH40/WN20 detected, buffer is %u bits length", bitbuffer.bits_per_row[row])

        # remove preamble, keep whole payload
        bitbuffer.extract_bytes(row, start_pos + 24, b, 18 * 8)
        msg_type = b[0]

        if msg_type == wh31e_type_code or msg_type == wh31b_type_code:
            if crc8(b, 6, 0x31, 0x00):
                decoder.logf(1, fn, "WH31E/WH31B (%d) bad CRC", msg_type)
                continue  # DECODE_FAIL_MIC
            if (add_bytes(b, 6) - b[6]) & 0xFF:
                decoder.logf(1, fn, "WH31E/WH31B (%d) bad SUM", msg_type)
                continue  # DECODE_FAIL_MIC

            id_ = b[1]
            batt_low = (b[2] & 0x04) >> 2
            channel = ((b[2] & 0x70) >> 4) + 1
            temp_raw = ((b[2] & 0x03) << 8) | b[3]
            temp_c = f32((temp_raw - 400) * f32(0.1))
            humidity = b[4]
            extra = "%02x%02x%02x%02x%02x" % (b[6], b[7], b[8], b[9], b[10])

            decoder.output_data(data_make(
                "model", "", DATA_COND, msg_type == 0x30, DATA_STRING, "AmbientWeather-WH31E",
                "model", "", DATA_COND, msg_type == 0x37, DATA_STRING, "AmbientWeather-WH31B",
                "id", "", DATA_INT, id_,
                "channel", "Channel", DATA_INT, channel,
                "battery_ok", "Battery", DATA_INT, int(not batt_low),
                "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
                "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
                "data", "Extra Data", DATA_STRING, extra,
                "mic", "Integrity", DATA_STRING, "CRC"))
            events += 1

        elif msg_type == 0x52:
            # WH31E (others?) RCC
            if crc8(b, 10, 0x31, 0x00):
                decoder.log(1, fn, "WH31E RCC bad CRC")
                continue  # DECODE_FAIL_MIC
            if (add_bytes(b, 10) - b[10]) & 0xFF:
                decoder.log(1, fn, "WH31E RCC bad SUM")
                continue  # DECODE_FAIL_MIC

            id_ = b[1]
            unknown = b[2]
            year = ((b[3] & 0xF0) >> 4) * 10 + (b[3] & 0x0F) + 2000
            month = ((b[4] & 0x10) >> 4) * 10 + (b[4] & 0x0F)
            day = ((b[5] & 0x30) >> 4) * 10 + (b[5] & 0x0F)
            hours = ((b[6] & 0x30) >> 4) * 10 + (b[6] & 0x0F)
            minutes = ((b[7] & 0x70) >> 4) * 10 + (b[7] & 0x0F)
            seconds = ((b[8] & 0x70) >> 4) * 10 + (b[8] & 0x0F)
            clock_str = "%04d-%02d-%02dT%02d:%02d:%02dZ" % (year, month, day, hours, minutes, seconds)

            decoder.output_data(data_make(
                "model", "", DATA_STRING, "AmbientWeather-WH31E",
                "id", "Station ID", DATA_INT, id_,
                "data", "Unknown", DATA_INT, unknown,
                "radio_clock", "Radio Clock", DATA_STRING, clock_str,
                "mic", "Integrity", DATA_STRING, "CRC"))
            events += 1

        elif msg_type == 0x40:
            # WH40
            if crc8(b, 8, 0x31, 0x00):
                decoder.log(1, fn, "WH40 bad CRC")
                continue  # DECODE_FAIL_MIC
            if (add_bytes(b, 8) - b[8]) & 0xFF:
                decoder.log(1, fn, "WH40 bad SUM")
                continue  # DECODE_FAIL_MIC

            id_ = ((b[1] & 0x0f) << 16) | (b[2] << 8) | b[3]
            battery_v = b[4] & 0x1f
            battery_lvl = 0 if battery_v <= 9 else 100 * (battery_v - 9) // 6  # 0.9V-1.5V is 0-100
            rain_raw = (b[5] << 8) | b[6]
            extra = "%02x%02x%02x%02x%02x" % (b[9], b[10], b[11], b[12], b[13])
            if battery_lvl > 100:
                battery_lvl = 100

            decoder.output_data(data_make(
                "model", "", DATA_STRING, "EcoWitt-WH40",
                "id", "", DATA_FORMAT, "%05x", DATA_INT, id_,
                "battery_V", "Battery Voltage", DATA_COND, battery_v != 0, DATA_FORMAT, "%f V", DATA_DOUBLE,
                f32(battery_v * f32(0.1)),
                "battery_ok", "Battery level", DATA_COND, battery_v != 0, DATA_DOUBLE, f32(battery_lvl * f32(0.01)),
                "rain_mm", "Total Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_raw * 0.1,
                "data", "Extra Data", DATA_STRING, extra,
                "mic", "Integrity", DATA_STRING, "CRC"))
            events += 1

        elif msg_type == 0x20:
            # WN20 - 10 byte payload: TYPE PAD ID ID FV RAIN RAIN UNK CRC SUM
            if crc8(b, 9, 0x31, 0x00):
                decoder.log(1, fn, "WN20 bad CRC")
                continue  # DECODE_FAIL_MIC
            if (add_bytes(b, 9) - b[9]) & 0xFF:
                decoder.log(1, fn, "WN20 bad SUM")
                continue  # DECODE_FAIL_MIC

            id_ = (b[2] << 8) | b[3]
            battery_raw = b[4]
            battery_v = f32(battery_raw * f32(0.02))  # 2xAAA, nominal ~3.0V
            battery_lvl = 0 if battery_raw <= 90 else 100 * (battery_raw - 90) // 60  # 1.8V-3.0V is 0-100
            rain_raw = (b[5] << 8) | b[6]
            extra = "%02x%02x%02x%02x%02x" % (b[10], b[11], b[12], b[13], b[14])
            if battery_lvl > 100:
                battery_lvl = 100

            decoder.output_data(data_make(
                "model", "", DATA_STRING, "EcoWitt-WN20",
                "id", "", DATA_INT, id_,
                "battery_V", "Battery Voltage", DATA_FORMAT, "%.2f V", DATA_DOUBLE, battery_v,
                "battery_ok", "Battery OK", DATA_INT, int(battery_lvl > 0),
                "battery_pct", "Battery level", DATA_INT, battery_lvl,
                "rain_mm", "Total Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_raw * 0.1,
                "data", "Extra Data", DATA_STRING, extra,
                "mic", "Integrity", DATA_STRING, "CRC"))
            events += 1

        elif msg_type == 0x68:
            # WS68
            if crc8(b, 15, 0x31, 0x00):
                decoder.log(1, fn, "WS68 bad CRC")
                continue  # DECODE_FAIL_MIC
            if (add_bytes(b, 15) - b[15]) & 0xFF:
                decoder.log(1, fn, "WS68 bad SUM")
                continue  # DECODE_FAIL_MIC

            id_ = (b[2] << 8) | b[3]
            lux_raw = (b[4] << 8) | b[5]
            light_lux = lux_raw * 10
            batt = b[6]
            batt_ok = int(batt > 0x20)  # wild guess
            wspeed = ((b[7] & 0x10) << 4) | b[10]
            wdir = ((b[7] & 0x20) << 3) | b[11]
            wgust = ((b[7] & 0x40) << 2) | b[12]
            uvindex = int(f32(b[13] * f32(0.1)))
            extra = "%02x%01x" % (b[16], b[17] >> 4)

            decoder.output_data(data_make(
                "model", "", DATA_STRING, "EcoWitt-WS68",
                "id", "", DATA_INT, id_,
                "battery_raw", "Battery Raw", DATA_INT, batt,
                "battery_ok", "Battery OK", DATA_INT, batt_ok,
                "light_lux", "Lux", DATA_FORMAT, "%u lux", DATA_INT, light_lux,
                "wind_avg_m_s", "Wind Speed", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, f32(wspeed * f32(0.1)),
                "wind_max_m_s", "Wind Gust", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, f32(wgust * f32(0.1)),
                "uvi", "UV Index", DATA_FORMAT, "%.0f", DATA_DOUBLE, float(uvindex),
                "wind_dir_deg", "Wind dir", DATA_INT, wdir,
                "data", "Extra Data", DATA_STRING, extra,
                "mic", "Integrity", DATA_STRING, "CRC"))
            events += 1

        else:
            decoder.logf(1, fn, "unknown message type %02x (expected 0x20/0x30/0x40/0x68)", msg_type)

    return events
