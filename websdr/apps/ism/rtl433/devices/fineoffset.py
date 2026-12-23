"""Fine Offset Electronics sensor protocol: WH2 / WH5 / Telldus / TFA-303225 (OOK PWM) and the FSK PCM family
WH25 / WH32 / WH32B / WH24 / WH65B / WS69 / WH0290 (Ecowitt WH41).

Ported from rtl_433 src/devices/fineoffset.c (GPL-2.0-or-later), Copyright (C) 2017 Tommy Vestermark,
Enhanced (C) 2019 Christian W. Zuckschwerdt <zany@triq.net>, Added WH51 Soil Moisture Sensor (C) 2019 Marco Di Leo.

All five ``r_device`` entries are ported: ``fineoffset_WH2``, ``fineoffset_wh5rb``, ``fineoffset_WH25`` (with its WH24 and
WH0290 helper callbacks), ``fineoffset_WH51`` and ``fineoffset_WH0530`` (with the Alecto WS-1200 v1 / v2 / DCF callbacks).
"""
from ..bit_util import add_bytes, crc8, f32, xor_bytes
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

MODEL_WH2 = 2
MODEL_WH2A = 3
MODEL_WH5 = 5
MODEL_TP = 7
MODEL_TFA303225 = 8
MODEL_WH24 = 24  # internal identifier for model WH24, family code is always 0x24
MODEL_WH65 = 65  # internal identifier for model WH65, family code is always 0x24
MODEL_WS69 = 69  # internal identifier for model WS69, family code is always 0x24

_PREAMBLE = bytes([0xAA, 0x2D, 0xD4])  # part of preamble and sync word


@device(key="fineoffset_WH2", name="Fine Offset Electronics, WH2, WH5, Telldus Temperature/Humidity/Rain Sensor",
        modulation=OOK_PULSE_PWM, short_width=500, long_width=1500, reset_limit=1200, tolerance=160,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "mic"])
def fineoffset_WH2_decode(decoder, bitbuffer):
    bb = bitbuffer.bb
    b = bytearray(6)

    if bitbuffer.bits_per_row[0] == 48 and bb[0][0] == 0xFF:  # WH2
        bitbuffer.extract_bytes(0, 8, b, 40)
        model_num = MODEL_WH2
    elif bitbuffer.bits_per_row[0] == 55 and bb[0][0] == 0xFE:  # WH2A, TFA-303225
        bitbuffer.extract_bytes(0, 7, b, 48)
        # TFA-303225 is temperature-only and always sets the humidity byte to 0xFF
        model_num = MODEL_TFA303225 if b[3] == 0xff else MODEL_WH2A
    elif bitbuffer.bits_per_row[0] == 47 and bb[0][0] == 0xFE:  # WH5
        bitbuffer.extract_bytes(0, 7, b, 40)
        model_num = MODEL_WH5  # Note: this could also be a Rosenborg-66796
    elif bitbuffer.bits_per_row[0] == 49 and bb[0][0] == 0xFF and (bb[0][1] & 0x80) == 0x80:  # Telldus
        bitbuffer.extract_bytes(0, 9, b, 40)
        model_num = MODEL_TP
    else:
        return DECODE_ABORT_LENGTH

    # Validate package
    if b[4] != crc8(b, 4, 0x31, 0):  # x8 + x5 + x4 + 1 (x8 is implicit)
        return DECODE_FAIL_MIC
    if model_num == MODEL_TFA303225 and (add_bytes(b, 5) & 0xff) != b[5]:
        return DECODE_FAIL_MIC

    # Nibble 2 contains type, must be 0x04 -- or is this a (battery) flag maybe? please report.
    type_ = b[0] >> 4
    if type_ != 4:
        decoder.logf(1, "fineoffset_WH2_decode", "Unknown type: (%d) %d", model_num, type_)
        return DECODE_FAIL_SANITY

    # Nibble 3,4 contains id
    id_ = ((b[0] & 0x0F) << 4) | ((b[1] & 0xF0) >> 4)

    # Nibble 5,6,7 contains 12 bits of temperature
    temp = ((b[1] & 0x0F) << 8) | b[2]
    low_battery = 0
    if model_num == MODEL_TFA303225:
        # The top bit is a low-battery indicator, not part of the magnitude.
        low_battery = (temp & 0x800) != 0
        temp &= 0x7FF
        # The temperature is unsigned offset by 40 C and scaled by 10
        temp -= 400
    elif model_num == MODEL_WH5:
        # The temperature is unsigned offset by 40 C and scaled by 10
        temp -= 400
    else:  # WH2, Telldus, WH2A
        # The temperature is signed magnitude and scaled by 10
        if temp & 0x800:
            temp &= 0x7FF  # remove sign bit
            temp = -temp  # reverse magnitude
    temperature = f32(temp * f32(0.1))

    # WH5 shares its exact wire format with the disabled-by-default Rosenborg-66796 decoder; reject implausible
    # temperatures for WH5 as an independent filter for that overlap.
    if model_num == MODEL_WH5 and (temperature < -40.0 or temperature > 60.0):
        decoder.logf(2, "fineoffset_WH2_decode", "implausible temperature: %.1f C", temperature)
        return DECODE_FAIL_SANITY

    # Nibble 8,9 contains humidity
    humidity = b[3]

    decoder.output_data(data_make(
        "model", "", DATA_COND, model_num == MODEL_WH2, DATA_STRING, "Fineoffset-WH2",
        "model", "", DATA_COND, model_num == MODEL_WH2A, DATA_STRING, "Fineoffset-WH2A",
        "model", "", DATA_COND, model_num == MODEL_WH5, DATA_STRING, "Fineoffset-WH5",
        "model", "", DATA_COND, model_num == MODEL_TP, DATA_STRING, "Fineoffset-TelldusProove",
        "model", "", DATA_COND, model_num == MODEL_TFA303225, DATA_STRING, "TFA-303225",
        "id", "ID", DATA_INT, id_,
        "battery_ok", "Battery", DATA_COND, model_num == MODEL_TFA303225, DATA_INT, int(not low_battery),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "humidity", "Humidity", DATA_COND, humidity != 0xff, DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


_UVI_UPPER = (432, 851, 1210, 1570, 2017, 2450, 2761, 3100, 3512, 3918, 4277, 4650, 5029)


def fineoffset_WH24_callback(decoder, bitbuffer):
    """WH24, WH65B and WS69 weather stations (FSK PCM); reached through ``fineoffset_WH25_callback``."""
    fn = "fineoffset_WH24_callback"
    n = bitbuffer.bits_per_row[0]

    # Validate package, WH24 nominal size is 196 bit periods, WH65 is 209 bit periods, WS69 is 260 bits.
    if n < 190 or n > 268:
        decoder.logf(1, fn, "wrong package size %u", n)
        return DECODE_ABORT_LENGTH

    # Find a data package and extract data buffer
    bit_offset = bitbuffer.search(0, 0, _PREAMBLE, len(_PREAMBLE) * 8) + len(_PREAMBLE) * 8
    if bit_offset + 17 * 8 > n:  # Did not find a big enough package
        decoder.log_bitbuffer(1, fn, bitbuffer, "short package. Header index: %u" % bit_offset)
        return DECODE_ABORT_LENGTH

    # Classification heuristics
    if n - bit_offset - 17 * 8 < 8:
        type_ = MODEL_WH24 if bit_offset < 61 else MODEL_WH65  # nominal 3 bits postamble
    else:
        type_ = MODEL_WH65  # nominal 12 bits postamble
    if n > 215:  # minimum 27*8=216
        type_ = MODEL_WS69  # nominal 260 bits

    b = bytearray(17 + 8)  # aligned packet data, 17 bytes general, 25 bytes for WS69
    bitbuffer.extract_bytes(0, bit_offset, b, 25 * 8)
    decoder.log_bitrow(1, fn, b, 25 * 8, "Raw @ bit_offset [%u]" % bit_offset)

    if b[0] != 0x24:  # Check for family code 0x24
        decoder.logf(1, fn, "unknown family code: 0x%02x", b[0])
        return DECODE_FAIL_SANITY

    # Verify checksum, same as other FO Stations: Reverse 1Wire CRC (poly 0x131)
    crc = crc8(b, 16, 0x31, 0x00)
    sum_ = add_bytes(b, 16) & 0xFF
    if crc != 0 or sum_ != b[16]:
        decoder.logf(1, fn, "Checksum error: %02x %02x", crc, sum_)
        return DECODE_FAIL_MIC

    pressure_hpa = f32(-1.0)
    if type_ == MODEL_WS69:
        pressure_raw = b[17] << 16 | b[18] << 8 | b[19]  # 0x01ffff if invalid
        p_crc = crc8(b, 24, 0x31, 0x00)
        p_sum = add_bytes(b, 24) & 0xFF
        if p_crc != 0 or p_sum != b[24]:
            decoder.logf(1, fn, "Checksum error in pressure: %02x %02x", p_crc, p_sum)
        elif pressure_raw < 0x01ffff:
            pressure_hpa = f32(pressure_raw * f32(0.01))

    # Decode data
    id_ = b[1]  # changes on battery change
    wind_dir = b[2] | (b[3] & 0x80) << 1  # range 0-359 deg, 0x1ff if invalid
    low_battery = (b[3] & 0x08) >> 3
    temp_raw = (b[3] & 0x07) << 8 | b[4]  # 0x7ff if invalid
    temperature = f32((temp_raw - 400) * f32(0.1))  # range -40.0-60.0 C
    humidity = b[5]  # 0xff if invalid
    wind_speed_raw = b[6] | (b[3] & 0x10) << 4  # 0x1ff if invalid

    # Wind speed factor is 1.12 m/s (1.19 per specs?) for WH24, 0.51 m/s for WH65
    # Rain cup each count is 0.3mm for WH24, 0.01inch (0.254mm) for WH65
    if type_ == MODEL_WH24:
        wind_speed_factor = f32(1.12)
        rain_cup_count = f32(0.3)
    else:
        wind_speed_factor = f32(0.51)
        rain_cup_count = f32(0.254)

    # Wind speed is scaled by 8, wind speed = raw / 8 * 1.12 m/s (0.51 for WH65)
    wind_speed_ms = f32(f32(wind_speed_raw * f32(0.125)) * wind_speed_factor)
    gust_speed_raw = b[7]  # 0xff if invalid
    # Wind gust is unscaled, multiply by wind speed factor 1.12 m/s
    gust_speed_ms = f32(gust_speed_raw * wind_speed_factor)
    rainfall_raw = b[8] << 8 | b[9]  # rain tip counter
    rainfall_mm = f32(rainfall_raw * rain_cup_count)  # each tip is 0.3mm / 0.254mm
    uv_raw = b[10] << 8 | b[11]  # range 0-20000, 0xffff if invalid
    light_raw = b[12] << 16 | b[13] << 8 | b[14]  # 0xffffff if invalid
    light_lux = light_raw * 0.1  # range 0.0-300000.0lux

    uv_index = 0
    while uv_index < 13 and _UVI_UPPER[uv_index] < uv_raw:
        uv_index += 1

    decoder.output_data(data_make(
        "model", "", DATA_COND, type_ == MODEL_WH24, DATA_STRING, "Fineoffset-WH24",
        "model", "", DATA_COND, type_ == MODEL_WH65, DATA_STRING, "Fineoffset-WH65B",
        "model", "", DATA_COND, type_ == MODEL_WS69, DATA_STRING, "Fineoffset-WS69",
        "id", "ID", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not low_battery),
        "temperature_C", "Temperature", DATA_COND, temp_raw != 0x7ff, DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "humidity", "Humidity", DATA_COND, humidity != 0xff, DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "pressure_hPa", "Pressure", DATA_COND, pressure_hpa >= 0, DATA_FORMAT, "%.2f hPa", DATA_DOUBLE, pressure_hpa,
        "wind_dir_deg", "Wind direction", DATA_COND, wind_dir != 0x1ff, DATA_INT, wind_dir,
        "wind_avg_m_s", "Wind speed", DATA_COND, wind_speed_raw != 0x1ff, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE,
        wind_speed_ms,
        "wind_max_m_s", "Gust speed", DATA_COND, gust_speed_raw != 0xff, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE,
        gust_speed_ms,
        "rain_mm", "Rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rainfall_mm,
        "uv", "UV", DATA_COND, uv_raw != 0xffff, DATA_INT, uv_raw,
        "uvi", "UV Index", DATA_COND, uv_raw != 0xffff, DATA_FORMAT, "%.0f", DATA_DOUBLE, float(uv_index),
        "light_lux", "Light", DATA_COND, light_raw != 0xffffff, DATA_FORMAT, "%.1f lux", DATA_DOUBLE, light_lux,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


def fineoffset_WH0290_callback(decoder, bitbuffer):
    """WH0290 / Ecowitt WH41 air quality monitor (FSK PCM); reached through ``fineoffset_WH25_callback``."""
    fn = "fineoffset_WH0290_callback"
    bit_offset = bitbuffer.search(0, 0, _PREAMBLE, len(_PREAMBLE) * 8) + len(_PREAMBLE) * 8
    if bit_offset + 8 * 8 > bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        decoder.log_bitbuffer(1, fn, bitbuffer, "short package. Row length: %u. Header index: %u" % (
            bitbuffer.bits_per_row[0], bit_offset))
        return DECODE_ABORT_LENGTH

    b = bytearray(8)
    bitbuffer.extract_bytes(0, bit_offset, b, 8 * 8)

    # Verify checksum, same as other FO Stations: Reverse 1Wire CRC (poly 0x131)
    crc = crc8(b, 6, 0x31, 0x00)
    checksum = 0
    for n in range(7):
        checksum = (checksum + b[n]) & 0xFF
    if crc != b[6] or checksum != b[7]:
        decoder.logf(1, fn, "Checksum error: %02x %02x", crc, checksum)
        return DECODE_FAIL_MIC

    # Decode data
    family = b[0]
    id_ = b[1]
    unknown1 = 1 if (b[2] & 0x80) else 0
    pm25 = (b[2] & 0x3f) << 8 | b[3]
    pm100 = (b[4] & 0x3f) << 8 | b[5]
    battery_bars = (b[2] & 0x40) >> 4 | (b[4] & 0xC0) >> 6  # out of 5
    battery_ok = f32(battery_bars * f32(0.2))  # convert out of 5 bars to 0 (0 bars) to 1 (5 bars)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Fineoffset-WH0290",
        "id", "ID", DATA_INT, id_,
        "battery_ok", "Battery level", DATA_FORMAT, "%.1f", DATA_DOUBLE, battery_ok,
        "pm2_5_ug_m3", "2.5um Fine Particulate Matter", DATA_FORMAT, "%d ug/m3", DATA_INT, pm25 // 10,
        "estimated_pm10_0_ug_m3", "Estimate of 10um Coarse Particulate Matter", DATA_FORMAT, "%d ug/m3", DATA_INT,
        pm100 // 10,
        "family", "FAMILY", DATA_INT, family,
        "unknown1", "UNKNOWN1", DATA_INT, unknown1,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="fineoffset_WH25",
        name="Fine Offset Electronics, WH25, WH32, WH32B, WN32B, WH24, WH65, WS69, HP1000, Misol WS2320 "
             "Temperature/Humidity/Pressure Sensor",
        modulation=FSK_PULSE_PCM, short_width=58, long_width=58, reset_limit=20000,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "pressure_hPa",
                # WH24
                "wind_dir_deg", "wind_avg_m_s", "wind_max_m_s", "rain_mm", "uv", "uvi", "light_lux",
                # WH0290
                "pm2_5_ug_m3", "estimated_pm10_0_ug_m3", "family", "unknown1", "mic"])
def fineoffset_WH25_callback(decoder, bitbuffer):
    fn = "fineoffset_WH25_callback"
    type_ = 25
    n = bitbuffer.bits_per_row[0]

    # Validate package
    if n < 160:
        # Nominal length of WH0290 is 129 bits
        return fineoffset_WH0290_callback(decoder, bitbuffer)  # abort and try WH0290
    elif n < 190:
        # Nominal length of WN32B is 173 bits
        type_ = 32  # new WN32B
    elif n < 440:  # Nominal size is 488 bit periods
        return fineoffset_WH24_callback(decoder, bitbuffer)  # abort and try WH24, WH65, HP1000
    if n > 510:  # WH32B has nominal size of 971 bit periods
        type_ = 32

    # Find a data package and extract data payload
    # Nominal index of WH25 is 367, and 123, 570 for WH32B
    bit_offset = bitbuffer.search(0, 0, _PREAMBLE, len(_PREAMBLE) * 8) + len(_PREAMBLE) * 8
    if bit_offset + 8 * 8 > n:  # Did not find a big enough package
        decoder.log_bitbuffer(1, fn, bitbuffer, "short package. Header index: %u" % bit_offset)
        return DECODE_ABORT_LENGTH

    b = bytearray(8)
    bitbuffer.extract_bytes(0, bit_offset, b, 8 * 8)
    decoder.log_bitrow(2, fn, b, 8 * 8, "Packet")

    # Verify type code
    msg_type = b[0] & 0xf0
    if type_ == 32 and msg_type == 0xd0:
        # this is an older "WH32", does not have a barometric sensor
        type_ = 31
    elif msg_type != 0xe0:
        decoder.logf(1, fn, "Msg type unknown: 0x%02x", b[0])
        if b[0] == 0x41:
            return fineoffset_WH0290_callback(decoder, bitbuffer)  # abort and try WH0290
        return DECODE_ABORT_EARLY

    # Verify checksum
    if (add_bytes(b, 6) & 0xff) - b[6]:
        decoder.log_bitrow(1, fn, b, 8 * 8, "Checksum error")
        return DECODE_FAIL_MIC

    # Verify xor-sum
    bitsum = xor_bytes(b, 6)
    bitsum = ((bitsum & 0x0f) << 4) | (bitsum >> 4)  # Swap nibbles
    if type_ == 25 and bitsum != b[7]:  # only check for WH25
        decoder.log_bitrow(1, fn, b, 8 * 8, "Bitsum error")
        return DECODE_FAIL_MIC

    # Decode data
    id_ = ((b[0] & 0x0f) << 4) | (b[1] >> 4)
    low_battery = (b[1] & 0x08) >> 3
    temp_raw = (b[1] & 0x03) << 8 | b[2]  # 0x7ff if invalid
    temperature = f32((temp_raw - 400) * f32(0.1))  # range -40.0-60.0 C
    humidity = b[3]
    pressure_raw = b[4] << 8 | b[5]
    pressure = f32(pressure_raw * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_COND, type_ == 31, DATA_STRING, "Fineoffset-WH32",
        "model", "", DATA_COND, type_ == 32, DATA_STRING, "Fineoffset-WH32B",
        "model", "", DATA_COND, type_ == 25, DATA_STRING, "Fineoffset-WH25",
        "id", "ID", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not low_battery),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "pressure_hPa", "Pressure", DATA_COND, pressure_raw != 0xffff, DATA_FORMAT, "%.1f hPa", DATA_DOUBLE, pressure,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1



@device(key="fineoffset_wh5rb",
        name="Agimex Rosenborg 66796 (collides with Fine Offset Electronics WH5) Temperature/Humidity Sensor",
        modulation=OOK_PULSE_PWM, short_width=500, long_width=1500, reset_limit=1200, tolerance=160, disabled=1,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "mic"])
def fineoffset_WH5RB_decode(decoder, bitbuffer):
    bb = bitbuffer.bb

    if bitbuffer.bits_per_row[0] != 47 or bb[0][0] != 0xFE:
        return DECODE_ABORT_EARLY

    b = bytearray(6)
    bitbuffer.extract_bytes(0, 7, b, 40)

    # Validate package
    if b[4] != crc8(b, 4, 0x31, 0):  # x8 + x5 + x4 + 1 (x8 is implicit)
        return DECODE_FAIL_MIC

    # Nibble 2 contains type, must be 0x04 -- or is this a (battery) flag maybe? please report.
    type_ = b[0] >> 4
    if type_ != 4:
        decoder.logf(1, "fineoffset_WH5RB_decode", "Unknown type: (%d)", type_)
        return DECODE_FAIL_SANITY

    # Nibble 3,4 contains id
    id_ = ((b[0] & 0x0F) << 4) | ((b[1] & 0xF0) >> 4)

    # Nibble 5,6,7 contains 12 bits of temperature
    temp_raw = ((b[1] & 0x0F) << 8) | b[2]
    # The temperature is signed magnitude and scaled by 10
    if temp_raw & 0x800:
        temp_raw &= 0x7FF  # remove sign bit
        temp_raw = -temp_raw  # reverse magnitude
    temperature = f32(temp_raw * f32(0.1))

    # Nibble 8,9 contains humidity
    humidity = b[3]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Rosenborg-66796",
        "id", "ID", DATA_INT, id_,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "humidity", "Humidity", DATA_COND, humidity != 0xff, DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="fineoffset_WH51", name="Fine Offset Electronics/Ecowitt WH51, WN31, SwitchDoc Labs SM23 Soil Moisture Sensor",
        modulation=FSK_PULSE_PCM, short_width=58, long_width=58, reset_limit=5000,
        fields=["model", "id", "battery_ok", "battery_mV", "moisture", "boost", "ad_raw", "mic"])
def fineoffset_WH51_callback(decoder, bitbuffer):
    fn = "fineoffset_WH51_callback"
    b = bytearray(14)

    # Validate package
    if bitbuffer.bits_per_row[0] < 120:
        return DECODE_ABORT_LENGTH

    # Find a data package and extract data payload
    bit_offset = bitbuffer.search(0, 0, _PREAMBLE, len(_PREAMBLE) * 8) + len(_PREAMBLE) * 8
    if bit_offset + len(b) * 8 > bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        decoder.log_bitbuffer(1, fn, bitbuffer, "short package. Header index: %u" % bit_offset)
        return DECODE_ABORT_LENGTH
    bitbuffer.extract_bytes(0, bit_offset, b, len(b) * 8)

    # Verify family code
    if b[0] != 0x51:
        decoder.logf(1, fn, "Msg family unknown: 0x%02x", b[0])
        return DECODE_ABORT_EARLY

    # Verify checksum
    if (add_bytes(b, 13) & 0xff) != b[13]:
        decoder.log_bitrow(1, fn, b, len(b) * 8, "Checksum error")
        return DECODE_FAIL_MIC

    # Verify crc
    if crc8(b, 12, 0x31, 0) != b[12]:
        decoder.log_bitrow(1, fn, b, len(b) * 8, "Bitsum error")
        return DECODE_FAIL_MIC

    # Decode data
    id_ = "%02x%02x%02x" % (b[1], b[2], b[3])
    boost = (b[4] & 0xe0) >> 5
    battery_mv_bits = b[4] & 0x1f
    battery_mv = battery_mv_bits * 100
    ad_raw = ((b[7] & 0x01) << 8) | b[8]
    moisture = b[6]

    # 1600 mV and above is a new battery (100%), 1200 mV and below is empty (0%).
    if battery_mv_bits >= 16:
        battery_level = 1.0
    elif battery_mv_bits == 15:
        battery_level = f32(0.9)
    elif battery_mv_bits == 14:
        battery_level = f32(0.5)
    elif battery_mv_bits == 13:
        battery_level = f32(0.1)
    else:
        battery_level = 0.0

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Fineoffset-WH51",
        "id", "ID", DATA_STRING, id_,
        "battery_ok", "Battery level", DATA_DOUBLE, battery_level,
        "battery_mV", "Battery", DATA_FORMAT, "%d mV", DATA_INT, battery_mv,
        "moisture", "Moisture", DATA_FORMAT, "%u %%", DATA_INT, moisture,
        "boost", "Transmission boost", DATA_INT, boost,
        "ad_raw", "AD raw", DATA_INT, ad_raw,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


def alecto_ws1200v1_callback(decoder, bitbuffer):
    """Alecto WS-1200 V1.0 thermometer / rain unit; reached through ``fineoffset_WH0530_callback``."""
    bb = bitbuffer.bb
    b = bytearray(7)

    # Validate package
    if (bitbuffer.bits_per_row[0] != 63  # Match exact length to avoid false positives
            or (bb[0][0] >> 1) != 0x7F  # Check preamble (7 bits)
            or (bb[0][1] >> 5) != 0x3):  # Check message type (4 bits)
        return DECODE_ABORT_LENGTH

    bitbuffer.extract_bytes(0, 7, b, len(b) * 8)  # Skip first 7 bits

    # Verify checksum
    crc = crc8(b, 7, 0x31, 0)
    if crc:
        decoder.log_bitrow(1, "alecto_ws1200v1_callback", b, len(b) * 8, "Alecto WS-1200 v1.0: CRC error ")
        return DECODE_FAIL_MIC

    id_ = ((b[0] & 0x0f) << 4) | (b[1] >> 4)
    battery_low = (b[1] >> 3) & 0x1
    temp_raw = (b[1] & 0x7) << 8 | b[2]
    temperature = f32((temp_raw - 400) * f32(0.1))
    rainfall_raw = b[4] << 8 | b[3]  # rain tip counter
    rainfall = f32(rainfall_raw * f32(0.3))  # each tip is 0.3mm

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Alecto-WS1200v1",
        "id", "ID", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rainfall,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


def alecto_ws1200v2_dcf_callback(decoder, bitbuffer):
    """Alecto WS-1200 V2.0 DCF77 radio clock message; reached through ``alecto_ws1200v2_callback``."""
    bb = bitbuffer.bb
    b = bytearray(11)

    # Validate package
    if (bitbuffer.bits_per_row[0] != 95  # Match exact length to avoid false positives
            or (bb[0][0] >> 1) != 0x7F  # Check preamble (7 bits)
            or (bb[0][1] >> 1) != 0x52):  # Check message type (8 bits)
        return DECODE_ABORT_LENGTH

    bitbuffer.extract_bytes(0, 7, b, len(b) * 8)  # Skip first 7 bits

    # Verify CRC
    crc = crc8(b, 10, 0x31, 0)
    if crc:
        return DECODE_FAIL_MIC
    # Verify checksum
    sum_ = add_bytes(b, 10) - b[10]
    if sum_ & 0xff:
        decoder.log_bitrow(1, "alecto_ws1200v2_dcf_callback", b, len(b) * 8,
                           "Alecto WS-1200 v2.0 DCF77: Checksum error ")
        return DECODE_FAIL_MIC

    id_ = b[1]
    battery_low = (b[2] >> 7) & 0x1
    # date/time fields are actually bcd, just print as hex.
    date_y = b[4] + 0x2000
    date_m = b[5]
    date_d = b[6]
    time_h = b[7]
    time_m = b[8]
    time_s = b[9]
    clock_str = "%04x-%02x-%02xT%02x:%02x:%02x" % (date_y, date_m, date_d, time_h, time_m, time_s)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Alecto-WS1200v2",
        "id", "ID", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "radio_clock", "Radio Clock", DATA_STRING, clock_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


def alecto_ws1200v2_callback(decoder, bitbuffer):
    """Alecto WS-1200 V2.0 thermometer / rain unit; reached through ``fineoffset_WH0530_callback``."""
    bb = bitbuffer.bb
    b = bytearray(11)

    # Validate package
    if (bitbuffer.bits_per_row[0] != 95  # Match exact length to avoid false positives
            or (bb[0][0] >> 1) != 0x7F  # Check preamble (7 bits)
            or (bb[0][1] >> 5) != 0x3):  # Check message type
        return alecto_ws1200v2_dcf_callback(decoder, bitbuffer)

    bitbuffer.extract_bytes(0, 7, b, len(b) * 8)  # Skip first 7 bits

    # Verify CRC
    crc = crc8(b, 7, 0x31, 0)
    if crc:
        decoder.log_bitrow(1, "alecto_ws1200v2_callback", b, len(b) * 8, "Alecto WS-1200 v2.0: CRC error ")
        return DECODE_FAIL_MIC
    # Verify checksum
    sum_ = add_bytes(b, 7) - b[7]
    if sum_ & 0xff:
        decoder.log_bitrow(1, "alecto_ws1200v2_callback", b, len(b) * 8, "Alecto WS-1200 v2.0: Checksum error ")
        return DECODE_FAIL_MIC

    id_ = ((b[0] & 0x0f) << 4) | (b[1] >> 4)
    battery_low = (b[1] >> 3) & 0x1
    temp_raw = (b[1] & 0x7) << 8 | b[2]
    temperature = f32((temp_raw - 400) * f32(0.1))
    rainfall_raw = b[4] << 8 | b[3]  # rain tip counter
    rainfall = f32(rainfall_raw * f32(0.3))  # each tip is 0.3mm

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Alecto-WS1200v2",
        "id", "ID", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rainfall,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="fineoffset_WH0530", name="Fine Offset Electronics, WH0530 Temperature/Rain Sensor",
        modulation=OOK_PULSE_PWM, short_width=504, long_width=1480, reset_limit=1200, sync_width=0, tolerance=160,
        fields=["model", "id", "battery_ok", "temperature_C", "rain_mm", "radio_clock", "mic"])
def fineoffset_WH0530_callback(decoder, bitbuffer):
    bb = bitbuffer.bb
    b = bytearray(8)

    # try Alecto WS-1200 (v1, v2, DCF)
    if bitbuffer.bits_per_row[0] == 63:
        return alecto_ws1200v1_callback(decoder, bitbuffer)
    if bitbuffer.bits_per_row[0] == 95:
        return alecto_ws1200v2_callback(decoder, bitbuffer)

    # Validate package
    if bitbuffer.bits_per_row[0] != 71:  # Match exact length to avoid false positives
        return DECODE_ABORT_LENGTH

    if (bb[0][0] >> 1) != 0x7F or (bb[0][1] >> 5) != 0x3:  # Check preamble (7 bits) and message type
        return DECODE_ABORT_EARLY

    bitbuffer.extract_bytes(0, 7, b, len(b) * 8)  # Skip first 7 bits

    # Verify checksum
    crc = crc8(b, 7, 0x31, 0)
    sum_ = (add_bytes(b, 7) & 0xff) - b[7]

    if crc or sum_:
        decoder.log_bitrow(1, "fineoffset_WH0530_callback", b, len(b) * 8, "Checksum error")
        return DECODE_FAIL_MIC

    id_ = ((b[0] & 0x0f) << 4) | (b[1] >> 4)
    battery_low = (b[1] >> 3) & 0x1
    temp_raw = (b[1] & 0x7) << 8 | b[2]
    temperature = f32((temp_raw - 400) * f32(0.1))
    rainfall_raw = b[4] << 8 | b[3]  # rain tip counter
    rainfall = f32(rainfall_raw * f32(0.3))  # each tip is 0.3mm

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Fineoffset-WH0530",
        "id", "ID", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rainfall,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
