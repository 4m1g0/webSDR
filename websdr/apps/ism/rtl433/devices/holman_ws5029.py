"""AOK Electronic Limited weather station (Holman iWeather WS5029, Conrad Renkforce AOK-5056, Optex 990018, BIOWIN).

Ported from rtl_433 src/devices/holman_ws5029.c (GPL-2.0-or-later), Copyright (C) 2023 Bruno OCTAU (ProfBoc75),
(C) 2023 Christian W. Zuckschwerdt <zany@triq.net>, (C) 2019 Ryan Mounce <ryan@mounce.com.au> (PCM version),
(C) 2018 Brad Campbell (PWM version).

PCM version: FSK PCM 100 us, 917 MHz, preamble ``{48}0xAAAAAAAAAAAA`` + header ``{24}0x98F3A5``, 8-bit xor + reverse
Galois checksum. PWM version (older): FSK/OOK PWM inverted, ``xor_shift_bytes`` checksum.
"""
from ..bit_util import f32, lfsr_digest8_reflect, s16, u16, xor_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM, FSK_PULSE_PWM, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_FIELDS = ["model", "id", "temperature_C", "humidity", "battery_ok", "rain_mm", "wind_avg_km_h", "wind_dir_deg",
           "uvi", "light_lux", "counter", "mic"]

_WIND_DIR_DEGR = (0, 23, 45, 68, 90, 113, 135, 158, 180, 203, 225, 248, 270, 293, 315, 338)
_PREAMBLE_PCM = bytes([0xAA, 0xAA, 0xAA, 0x98, 0xF3, 0xA5])


@device(key="holman_ws5029pcm",
        name="AOK Weather Station rebrand Holman Industries iWeather WS5029, Conrad AOK-5056, Optex 990018",
        modulation=FSK_PULSE_PCM, short_width=100, long_width=100, reset_limit=19200, fields=_FIELDS)
def holman_ws5029pcm_decode(decoder, bitbuffer):
    b = bytearray(18)

    if bitbuffer.num_rows != 1:
        decoder.logf(1, "holman_ws5029pcm_decode", "Wrong number of rows (%d)", bitbuffer.num_rows)
        return DECODE_ABORT_EARLY

    bits = bitbuffer.bits_per_row[0]

    if bits < 192:  # too small
        return DECODE_ABORT_LENGTH

    pos = bitbuffer.search(0, 0, _PREAMBLE_PCM, len(_PREAMBLE_PCM) * 8)

    if pos >= bits:
        return DECODE_ABORT_EARLY

    decoder.logf(2, "holman_ws5029pcm_decode", "Found AOK preamble pos: %d", pos)

    pos += len(_PREAMBLE_PCM) * 8

    bitbuffer.extract_bytes(0, pos, b, len(b) * 8)

    chk_digest = b[12]
    chk_calc = xor_bytes(b, 12) & 0xFF
    # reverse Galois algorithm then (gen = 0x00, key = 0x31) PR #2419
    chk_expected = lfsr_digest8_reflect(bytes([chk_calc]), 1, 0x00, 0x31)

    if chk_expected != chk_digest:
        return DECODE_FAIL_MIC

    device_id = (b[0] << 8) | b[1]
    temp_raw = s16((b[2] << 8) | (b[3] & 0xf0))  # uses sign-extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))
    humidity = ((b[3] & 0x0f) << 4) | ((b[4] & 0xf0) >> 4)
    rain_raw = ((b[4] & 0x0f) << 8) | b[5]
    speed_kmh = float(b[6])
    direction_deg = _WIND_DIR_DEGR[(b[7] & 0xf0) >> 4]
    light_lux = ((b[8] & 0x7F) << 10) | (b[9] << 2) | ((b[10] & 0xC0) >> 6)

    if bits < 200 and light_lux == 0:  # model without UV LUX
        rain_mm = f32(rain_raw * f32(0.79))

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Holman-WS5029",
            "id", "Station ID", DATA_FORMAT, "%04X", DATA_INT, device_id,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "rain_mm", "Total rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
            "wind_avg_km_h", "Wind avg speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed_kmh,
            "wind_dir_deg", "Wind Direction", DATA_INT, direction_deg,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    elif bits < 221:  # model with UV LUX
        rain_mm = f32(rain_raw * f32(1.0))
        uv_index = ((b[7] & 0x07) << 1) | ((b[8] & 0x80) >> 7)
        battery_low = (b[10] & 0x30) >> 4
        counter = ((b[10] & 0x0f) << 8) | b[11]
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "AOK-5056",
            "id", "Station ID", DATA_FORMAT, "%04X", DATA_INT, device_id,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "rain_mm", "Total rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
            "wind_avg_km_h", "Wind avg speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed_kmh,
            "wind_dir_deg", "Wind Direction", DATA_INT, direction_deg,
            "uvi", "UV Index", DATA_FORMAT, "%.0f", DATA_DOUBLE, float(uv_index),
            "light_lux", "Lux", DATA_FORMAT, "%u", DATA_INT, light_lux,
            "counter", "Counter", DATA_FORMAT, "%u", DATA_INT, counter,
            "battery_ok", "battery", DATA_FORMAT, "%u", DATA_INT, int(not battery_low),
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    return 0


def xor_shift_bytes(message, num_bytes, shift_up):
    """``xor_shift_bytes`` used by the PWM device (see rtl_433 PR #2419)."""
    result0 = 0
    for i in range(0, num_bytes, 2):
        result0 ^= message[i]
    result1 = 0
    for i in range(1, num_bytes, 2):
        result1 ^= message[i]
    resultx = 0
    for j in range(7):
        if shift_up & (1 << j):
            resultx ^= (result0 << (j + 1)) & 0xFF
    return (result0 ^ result1 ^ resultx) & 0xFF


_PREAMBLE_PWM = bytes([0x55, 0x5a, 0x67])  # Preamble/Device inverted


def holman_ws5029pwm_decode(decoder, bitbuffer):
    # Data is inverted, but all these checks can be performed and validated prior to inverting the buffer.
    r = bitbuffer.find_repeated_row(3, 96)
    if r < 0 or bitbuffer.bits_per_row[r] != 96:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[r]

    # Test for preamble / device code
    if bytes(b[:3]) != _PREAMBLE_PWM:
        return DECODE_FAIL_SANITY

    # Invert data for processing
    bitbuffer.invert()

    chk_digest = b[10]
    chk_calc = xor_shift_bytes(b, 10, 0x18)

    if chk_calc != chk_digest:
        return DECODE_FAIL_MIC

    id_ = b[3]                                          # changes on each power cycle
    battery_low = b[4] & 0x80                           # High bit is low battery indicator
    temp_raw = u16(s16(((b[4] & 0x0f) << 12) | (b[5] << 4)))  # uint16_t temp_raw = (int16_t)(...) as in C
    temp_c = f32((temp_raw >> 4) * f32(0.1))            # (C promotes the uint16_t, no sign extension here)
    humidity = b[6]                                     # Simple 0-100 RH
    rain_mm = f32(((b[7] << 4) + (b[8] >> 4)) * f32(0.79))  # Multiplier tested empirically over 618 pulses
    speed_kmh = float(((b[8] & 0xF) << 4) + (b[9] >> 4))    # In discrete kph
    wind_dir = b[9] & 0xF                               # 4 bit wind direction, clockwise from North

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Holman-WS5029",
        "id", "", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "rain_mm", "Total rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
        "wind_avg_km_h", "Wind avg speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed_kmh,
        "wind_dir_deg", "Wind Direction", DATA_INT, int(wind_dir * 22.5),
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


device(key="holman_ws5029pwm", name="Holman Industries iWeather WS5029 weather station (older PWM)",
       modulation=FSK_PULSE_PWM, short_width=488, long_width=976, reset_limit=6000, gap_limit=2000,
       fields=_FIELDS)(holman_ws5029pwm_decode)

# OOK variant of the PWM protocol above, sold as BIOWIN / 2measure / Bioterm No. 270208 weather station (issue #1476).
device(key="holman_ws5029pwm_ook",
       name="Holman Industries iWeather WS5029 weather station (older PWM, OOK), BIOWIN 270208",
       modulation=OOK_PULSE_PWM, short_width=488, long_width=976, reset_limit=6000, gap_limit=2000,
       fields=_FIELDS)(holman_ws5029pwm_decode)
