"""Sainlogic SA8 Weather Station.

Ported from rtl_433 src/devices/sainlogic_sa8.c (GPL-2.0-or-later), Copyright (C) 2026 Bruno OCTAU (@ProfBoc75).

Also sold as Gevanti SA8. 433.92 MHz, OOK PCM signal, UART coded (8n1) after the sync word 0xfc95; 41 byte message
with ID, counter, temperature, humidity, wind gust/average/direction, rain, flags and a CRC-16 (only logged on error).
"""
from ..bit_util import crc16, extract_bytes_uart_8n1, f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="sainlogic_sa8", name="Sainlogic SA8, Gevanti SA8 Weather Station", modulation=OOK_PULSE_PCM,
        short_width=200, long_width=200, reset_limit=2500,
        fields=["model", "id", "battery_ok", "battery_mV", "counter", "temperature_C", "humidity", "wind_avg_m_s",
                "wind_max_m_s", "wind_dir_deg", "rain_mm", "unknown", "flags", "mic"])
def sainlogic_sa8_decode(decoder, bitbuffer):
    fn = "sainlogic_sa8_decode"
    preamble_pattern = bytes([0xfc, 0x95])
    b = bytearray(41)

    if bitbuffer.num_rows != 1:
        decoder.logf(2, fn, "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_ABORT_EARLY

    offset = bitbuffer.search(0, 0, preamble_pattern, 16) + 16

    if offset >= bitbuffer.bits_per_row[0]:
        decoder.log(2, fn, "Sync word not found")
        return DECODE_ABORT_EARLY

    num_bits = bitbuffer.bits_per_row[0] - offset
    num_bits = min(num_bits, len(b) * 10)
    length = extract_bytes_uart_8n1(bitbuffer.bb[0], offset, num_bits, b)

    if length < 41:
        decoder.log(2, fn, "Message too short")
        return DECODE_ABORT_LENGTH

    decoder.log_bitrow(1, fn, b, len(b) * 8, "UART decoded MSG")

    # the CRC is only guessed: report but do not reject
    crc_calculated = crc16(b[3:], 36, 0x8005, 0xffff)
    if crc_calculated != (b[40] << 8 | b[39]):
        decoder.log(2, fn, "CRC error")

    id_ = "%02x%02x%02x%02x%02x%02x" % (b[4], b[3], b[6], b[5], b[8], b[7])
    counter = b[16] << 8 | b[15]
    temp_raw = s16(b[20] << 8 | b[19])
    humidity = b[21]
    gust_raw = b[28] << 8 | b[27]
    wind_raw = b[30] << 8 | b[29]
    dir_degree = b[32] << 8 | b[31]
    rain_raw = b[34] << 8 | b[33]
    unknown = b[36] << 8 | b[35]  # may be rain/h counter
    battery_ok = (b[38] & 0x10) >> 4
    bat_mv = b[38] << 8 | b[37]  # bat level not confirmed, kept as battery flags

    temp_c = f32(temp_raw * f32(0.1))
    gust_km_h = f32(gust_raw * f32(0.036))  # original value is m/s but for Customary conversion, km/h is better
    wind_km_h = f32(wind_raw * f32(0.036))
    rain_mm = f32(rain_raw * f32(0.42893617))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Sainlogic-SA8",
        "id", "", DATA_STRING, id_,
        "battery_ok", "Battery_OK", DATA_INT, battery_ok,
        "counter", "Counter", DATA_INT, counter,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "wind_avg_km_h", "Wind avg speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, wind_km_h,
        "wind_max_km_h", "Wind max speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, gust_km_h,
        "wind_dir_deg", "Wind Direction", DATA_INT, dir_degree,
        "rain_mm", "Total rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
        "unknown", "Unknown", DATA_FORMAT, "%04x", DATA_INT, unknown,
        "flags", "Flags", DATA_FORMAT, "%04x", DATA_INT, bat_mv,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
