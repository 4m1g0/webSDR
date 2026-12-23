"""LaCrosse WS7000/WS2500 weather sensors (also sold by ELV and Conrad, related to ELV WS 2000).

Ported from rtl_433 src/devices/lacrosse_ws7000.c (GPL-2.0-or-later), Copyright (C) 2019 ReMiOS and Christian W. Zuckschwerdt <zany@triq.net>.

PWM 400 us / 800 us with fixed bit width of 1200 us. Messages are sent as nibbles (4 bits) with LSB sent first.
A frame is a preamble (10x bit "0", bit "1") followed by nibbles separated by a 1-bit:  P P S A D..D X C
Sensor types: 0 WS7000-27/28 thermo, 1 WS7000-22/25 thermo/hygro, 2 WS7000-16 rain, 3 WS7000-15 wind,
4 WS7000-20 thermo/hygro/barometer, 5 WS2500-19 brightness. X: XOR of the nibbles, C: (sum of all nibbles + 5) & 0xF.
"""
from ..bit_util import add_bytes, extract_nibbles_4b1s, f32, reflect_nibbles, xor_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


def _temperature(b):
    sign = -1 if (b[1] & 0x8) else 1
    return f32(f32((b[4] * 10) + (b[3] * 1) + f32(b[2] * f32(0.1))) * sign)


def _humidity(b):
    return int(f32((b[7] * 10) + (b[6] * 1) + f32(b[5] * f32(0.1))))


@device(key="lacrosse_ws7000", name="LaCrosse/ELV/Conrad WS7000/WS2500 weather sensors", modulation=OOK_PULSE_PWM,
        short_width=400, long_width=800, reset_limit=1100,
        fields=["model", "id", "channel", "rain_mm", "wind_avg_km_h", "wind_dir_deg", "wind_dev_deg", "temperature_C",
                "humidity", "pressure_hPa", "light_lux", "exposure_mins", "mic"])
def lacrosse_ws7000_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0x01])  # 8 bits
    data_size = [3, 6, 3, 6, 10, 7]  # data nibbles by sensor type
    b = bytearray(14)  # LaCrosse WS7000-20 meteo sensor: 14 nibbles
    start_pos = bitbuffer.search(0, 0, preamble_pattern, 8) + 8
    if start_pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY
    max_bits = min(14 * 5, bitbuffer.bits_per_row[0] - start_pos)
    length = extract_nibbles_4b1s(bitbuffer.bb[0], start_pos, max_bits, b)
    if length < 7:  # at least type, addr, 3 data, xor, add nibbles needed
        return DECODE_ABORT_LENGTH
    reflect_nibbles(b, length)
    type_ = b[0]
    addr = b[1] & 0x7
    id_ = (type_ << 4) | addr
    if type_ > 5:
        decoder.logf(2, "lacrosse_ws7000_decode", "LaCrosse-WS7000: unhandled sensor type (%d)", type_)
        return DECODE_ABORT_EARLY
    data_len = data_size[type_]
    if length < data_len:
        decoder.logf(2, "lacrosse_ws7000_decode", "LaCrosse-WS7000: short data (%u of %u)", length, data_len)
        return DECODE_ABORT_LENGTH
    # check xor sum
    if xor_bytes(b, length - 1):
        decoder.log(2, "lacrosse_ws7000_decode", "LaCrosse-WS7000: checksum error (xor)")
        return DECODE_FAIL_MIC
    # check add sum (all nibbles + 5)
    if ((add_bytes(b, length - 1) + 5) & 0xf) != b[length - 1]:
        decoder.log(2, "lacrosse_ws7000_decode", "LaCrosse-WS7000: checksum error (add)")
        return DECODE_FAIL_MIC
    if type_ == 0:
        # 0 = WS7000-27/28 Thermo sensor
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "LaCrosse-WS700027",
            "id", "", DATA_INT, id_,
            "channel", "", DATA_INT, addr,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, _temperature(b),
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    elif type_ == 1:
        # 1 = WS7000-22/25 Thermo/Humidity sensor
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "LaCrosse-WS700022",
            "id", "", DATA_INT, id_,
            "channel", "", DATA_INT, addr,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, _temperature(b),
            "humidity", "Humidity", DATA_INT, _humidity(b),
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    elif type_ == 2:
        # 2 = WS7000-16 Rain sensor
        rain = (b[4] << 8) | (b[3] << 4) | b[2]
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "LaCrosse-WS700016",
            "id", "", DATA_INT, id_,
            "channel", "", DATA_INT, addr,
            "rain_mm", "Rain counter", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain * 0.3,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    elif type_ == 3:
        # 3 = WS7000-15 Wind sensor
        speed = f32((b[4] * 10) + (b[3] * 1) + f32(b[2] * f32(0.1)))
        direction = float(((b[7] >> 2) * 100) + (b[6] * 10) + (b[5] * 1))
        deviation = f32((b[7] & 0x3) * f32(22.5))
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "LaCrosse-WS700015",
            "id", "", DATA_INT, id_,
            "channel", "", DATA_INT, addr,
            "wind_avg_km_h", "Wind speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed,
            "wind_dir_deg", "Wind direction", DATA_DOUBLE, direction,
            "wind_dev_deg", "Wind deviation", DATA_DOUBLE, deviation,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    elif type_ == 4:
        # 4 = WS7000-20 Thermo/Humidity/Barometer sensor
        pressure = (b[10] * 100) + (b[9] * 10) + (b[8] * 1) + 200
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "LaCrosse-WS700020",
            "id", "", DATA_INT, id_,
            "channel", "", DATA_INT, addr,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, _temperature(b),
            "humidity", "Humidity", DATA_INT, _humidity(b),
            "pressure_hPa", "Pressure", DATA_INT, pressure,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    elif type_ == 5:
        # 5 = WS2500-19 Brightness sensor
        brightness = (b[4] * 100) + (b[3] * 10) + (b[2] * 1)
        b_exponent = b[5]  # 10^exp
        exposition = (b[8] * 100) + (b[7] * 10) + (b[6] * 1)
        for _ in range(b_exponent, 0, -1):
            brightness = (brightness * 10) & 0xFFFFFFFF
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "LaCrosse-WS250019",
            "id", "", DATA_INT, id_,
            "channel", "", DATA_INT, addr,
            "light_lux", "Brightness", DATA_INT, brightness,
            "exposure_mins", "Exposition", DATA_INT, exposition,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    return DECODE_FAIL_SANITY  # should not be reached
