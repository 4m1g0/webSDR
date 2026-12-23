"""Fine Offset Electronics WS90 weather station (also sold by EcoWitt).

Ported from rtl_433 src/devices/fineoffset_ws90.c (GPL-2.0-or-later), Copyright (C) 2022 Christian W. Zuckschwerdt
<zany@triq.net>, protocol description by @davidefa; copy of fineoffset_ws80.c with changes for the WS90 by John Pochmara
<john@zoiedog.com>.

Preamble is aaaa aaaa aaaa, sync word is 2dd4. Packet layout (32 bytes, newer firmware appends 7 more):

    YY II II II LL LL BB FF TT HH WW DD GG VV PP PP R0 R1 R2 R3 R4 SS UU UU UU UU UU UU UU ZZ AA XX
"""
from ..bit_util import add_bytes, crc8, f32, s8
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="fineoffset_ws90", name="Fine Offset Electronics WS90 weather station", modulation=FSK_PULSE_PCM,
        short_width=58, long_width=58, reset_limit=3000,
        fields=["model", "id", "battery_ok", "battery_mV", "temperature_C", "temperature_fine_C", "humidity",
                "temperature_raw_C", "temperature_2_C", "pressure_hPa", "wind_dir_deg", "wind_avg_m_s", "wind_max_m_s",
                "uvi", "light_lux", "flags", "ultrasonic_status", "ultrasonic_signal", "ultrasonic_cfg", "unknown",
                "rain_mm", "rain_start", "rain_state", "rain_state_changes", "rain_intensity_sum", "piezo_waves",
                "piezo_rain_waves", "rain_adc_1", "rain_adc_2", "rain_adc_slope_1", "rain_adc_slope_2", "supercap_V",
                "firmware", "data", "mic"])
def fineoffset_ws90_decode(decoder, bitbuffer):
    fn = "fineoffset_ws90_decode"
    preamble = bytes([0xaa, 0xaa, 0x2d, 0xd4])  # 32 bit, part of preamble and sync word
    b = bytearray(39)  # 32 bytes, newer firmware appends 7 more

    # Validate package, WS90 nominal size is 345 bit periods
    if bitbuffer.bits_per_row[0] < 168 or bitbuffer.bits_per_row[0] > 500:
        decoder.log_bitbuffer(2, fn, bitbuffer, "abort length")
        return DECODE_ABORT_LENGTH

    # Find a data package and extract data buffer
    bit_offset = bitbuffer.search(0, 0, preamble, 32) + 32
    if bit_offset + 32 * 8 > bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        decoder.log_bitbuffer(2, fn, bitbuffer, "short package at %u (%u)" % (bit_offset, bitbuffer.bits_per_row[0]))
        return DECODE_ABORT_LENGTH

    # Extract package data, including the extension bytes if present
    length = (bitbuffer.bits_per_row[0] - bit_offset) // 8
    if length > len(b):
        length = len(b)
    bitbuffer.extract_bytes(0, bit_offset, b, length * 8)

    if b[0] != 0x90:  # Check for family code 0x90
        return DECODE_ABORT_EARLY

    decoder.logf(1, fn, "WS90 detected, buffer is %u bits length", bitbuffer.bits_per_row[0])

    # Verify checksum and CRC
    crc = crc8(b, 31, 0x31, 0x00)
    chk = add_bytes(b, 31) & 0xFF
    if crc != 0 or chk != b[31]:
        decoder.logf(1, fn, "Checksum error: %02x %02x (%02x)", crc, chk, b[31])
        return DECODE_FAIL_MIC

    # The extension bytes 32-38 have their own CRC (byte 37) and checksum (byte 38). The frame has no trailer, so the
    # last 1-5 bits are often lost by the demodulator; if the checksum byte is incomplete, accept the extension on its
    # CRC alone.
    has_ext = (length >= 38 and crc8(b, 38, 0x31, 0x00) == 0
               and (length < 39 or (add_bytes(b, 38) & 0xff) == b[38]))

    id_ = (b[1] << 16) | (b[2] << 8) | b[3]
    light_raw = (b[4] << 8) | b[5]
    light_lux = f32(light_raw * 10)  # Lux
    battery_mv = b[6] * 20  # mV
    battery_lvl = 0 if battery_mv < 1400 else (battery_mv - 1400) // 16  # 1.4V-3.0V is 0-100
    flags = b[7]  # to find the wind msb
    temp_raw = ((b[7] & 0x03) << 8) | b[8]
    temp_c = f32((temp_raw - 400) * f32(0.1))
    humidity = b[9]
    wind_avg = ((b[7] & 0x10) << 4) | b[10]
    wind_dir = ((b[7] & 0x20) << 3) | b[11]
    wind_max = ((b[7] & 0x40) << 2) | b[12]
    uv_index = b[13]
    pressure = ((b[14] & 0x3f) << 8) | b[15]  # 0.1 hPa, top 2 bits are ultrasonic status
    rain_raw = (b[19] << 8) | b[20]
    rain_start = (b[16] & 0x10) >> 4
    supercap_v = b[21] & 0x3f
    rain_state = b[21] >> 6
    rain_changes = b[16] >> 4
    rain_int_sum = ((b[16] & 0x0f) << 16) | (b[17] << 8) | b[18]
    piezo_waves = b[22]
    piezo_rain = b[23]
    rain_adc_1 = ((b[25] & 0x0f) << 8) | b[26]
    rain_adc_2 = (b[24] << 4) | (b[25] >> 4)
    rain_slope_1 = s8(b[28])
    rain_slope_2 = s8(b[27])
    firmware = b[29]
    temp_raw_ext = ((b[32] << 6) | (b[33] >> 2)) if has_ext else 0x3fff  # uncompensated
    temp_digit = (b[35] & 0x0f) if has_ext else 0xf  # 0.01 C digit
    ult_cfg = (b[36] >> 5) if has_ext else -1
    ult_status = b[14] >> 6
    ult_signal = ((b[7] & 0x80) >> 6) | ((b[7] & 0x08) >> 3)
    temp_2_raw = (((b[33] & 0x03) << 12) | (b[34] << 4) | (b[35] >> 4)) if has_ext else 0x3fff  # second sensor

    if battery_lvl > 100:  # More then 100%?
        battery_lvl = 100

    # b[19,20] is the rain sensor, b[21] is supercap_V
    extra = "%02x%02x%02x%02x%02x------%02x%02x%02x%02x%02x%02x%02x" % (
        b[14], b[15], b[16], b[17], b[18], b[22], b[23], b[24], b[25], b[26], b[27], b[28])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Fineoffset-WS90",
        "id", "ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "battery_ok", "Battery level", DATA_DOUBLE, f32(battery_lvl * f32(0.01)),
        "battery_mV", "Battery Voltage", DATA_FORMAT, "%d mV", DATA_INT, battery_mv,
        "temperature_C", "Temperature", DATA_COND, temp_raw != 0x3ff, DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "temperature_fine_C", "Temperature (0.01 C)", DATA_COND, temp_raw != 0x3ff and temp_digit != 0xf,
        DATA_FORMAT, "%.2f C", DATA_DOUBLE, f32((temp_raw * 10 + temp_digit - 4000) * f32(0.01)),
        "humidity", "Humidity", DATA_COND, humidity != 0xff, DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "temperature_raw_C", "Raw Temperature", DATA_COND, temp_raw_ext != 0x3fff, DATA_FORMAT, "%.2f C", DATA_DOUBLE,
        f32((temp_raw_ext - 4000) * f32(0.01)),
        "temperature_2_C", "Temperature 2", DATA_COND, temp_2_raw != 0x3fff, DATA_FORMAT, "%.2f C", DATA_DOUBLE,
        f32((temp_2_raw - 4000) * f32(0.01)),
        "pressure_hPa", "Pressure", DATA_COND, pressure != 0x3fff, DATA_FORMAT, "%.1f hPa", DATA_DOUBLE,
        f32(pressure * f32(0.1)),
        "wind_dir_deg", "Wind direction", DATA_COND, wind_dir != 0x1ff, DATA_INT, wind_dir,
        "wind_avg_m_s", "Wind speed", DATA_COND, wind_avg != 0x1ff, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE,
        f32(wind_avg * f32(0.1)),
        "wind_max_m_s", "Gust speed", DATA_COND, wind_max != 0x1ff, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE,
        f32(wind_max * f32(0.1)),
        "uvi", "UV Index", DATA_COND, uv_index != 0xff, DATA_FORMAT, "%.1f", DATA_DOUBLE, f32(uv_index * f32(0.1)),
        "light_lux", "Light", DATA_COND, light_raw != 0xffff, DATA_FORMAT, "%.1f lux", DATA_DOUBLE, light_lux,
        "flags", "Flags", DATA_FORMAT, "%02x", DATA_INT, flags,
        "ultrasonic_status", "Ultrasonic Status", DATA_INT, ult_status,
        "ultrasonic_signal", "Ultrasonic Signal", DATA_INT, ult_signal,
        "ultrasonic_cfg", "Ultrasonic Config", DATA_COND, ult_cfg >= 0, DATA_INT, ult_cfg,
        "rain_mm", "Total Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, f32(rain_raw * f32(0.1)),
        "rain_start", "Rain Start", DATA_INT, rain_start,
        "rain_state", "Rain State", DATA_INT, rain_state,
        "rain_state_changes", "Rain State Changes", DATA_INT, rain_changes,
        "rain_intensity_sum", "Rain Intensity Sum", DATA_INT, rain_int_sum,
        "piezo_waves", "Piezo Waves", DATA_INT, piezo_waves,
        "piezo_rain_waves", "Piezo Rain Waves", DATA_INT, piezo_rain,
        "rain_adc_1", "Rain ADC 1", DATA_INT, rain_adc_1,
        "rain_adc_2", "Rain ADC 2", DATA_INT, rain_adc_2,
        "rain_adc_slope_1", "Rain ADC Slope 1", DATA_INT, rain_slope_1,
        "rain_adc_slope_2", "Rain ADC Slope 2", DATA_INT, rain_slope_2,
        "supercap_V", "Supercap Voltage", DATA_COND, supercap_v != 0xff, DATA_FORMAT, "%.1f V", DATA_DOUBLE,
        f32(supercap_v * f32(0.1)),
        "firmware", "Firmware Version", DATA_INT, firmware,
        "data", "Extra Data", DATA_STRING, extra,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
