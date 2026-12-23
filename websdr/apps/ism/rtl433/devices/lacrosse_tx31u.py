"""LaCrosse TX31U-IT protocol (transmitter of the WS-1910TWC-IT, The Weather Channel).

Ported from rtl_433 src/devices/lacrosse_tx31u.c (GPL-2.0-or-later), Copyright (C) 2023 Craig Johnston.

FSK_PCM @915 MHz, 116 us/bit. Variable length protocol with 1-5 measurements of 2 bytes each, the first nibble of
each measurement identifies the sensor (0 temp BCD+400, 1 humidity BCD, 2 rain, 3 wind avg+dir, 4 wind max).
Preamble 0xaaaa, sync word 0x2dd4, then model/id/flags, measurements and crc8 (poly 0x31 init 0x00).
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_dbl, data_int, data_make, data_str
from ..registry import device

TX31U_MIN_LEN_BYTES = 9  # assume at least one measurement
TX31U_MAX_LEN_BYTES = 20  # actually shouldn't be more than 18, but we'll be generous


def BF_GET(y, start, length):
    return (y >> start) & ((1 << length) - 1)


def CHECK_BIT(y, pos):
    return 0 if (y & (1 << pos)) == 0 else 1


@device(key="lacrosse_tx31u", name="LaCrosse TX31U-IT, The Weather Channel WS-1910TWC-IT", modulation=FSK_PULSE_PCM,
        short_width=116, long_width=116, reset_limit=20000,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "wind_avg_km_h", "wind_max_km_h",
                "wind_dir_deg", "mic"])
def lacrosse_tx31u_decode(decoder, bitbuffer):
    # There will only be one row
    if bitbuffer.num_rows > 1:
        decoder.logf(1, "lacrosse_tx31u_decode", "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_FAIL_SANITY
    start_match = bytes([0xaa, 0xaa, 0x2d, 0xd4])  # preamble + sync word (32 bits)
    start_pos = bitbuffer.search(0, 0, start_match, len(start_match) * 8)
    if start_pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY
    msg_bytes = ((bitbuffer.bits_per_row[0] - start_pos) // 8) & 0xFF
    if msg_bytes < TX31U_MIN_LEN_BYTES:
        decoder.logf(1, "lacrosse_tx31u_decode", "Packet too short: %d bytes", msg_bytes)
        return DECODE_ABORT_LENGTH
    elif msg_bytes > TX31U_MAX_LEN_BYTES:
        decoder.logf(1, "lacrosse_tx31u_decode", "Packet too long: %d bytes", msg_bytes)
        return DECODE_ABORT_LENGTH
    else:
        decoder.logf(2, "lacrosse_tx31u_decode", "packet length: %d", msg_bytes)
    decoder.log(1, "lacrosse_tx31u_decode", "LaCrosse TX31U-IT detected")
    msg = bytearray(TX31U_MAX_LEN_BYTES + 1)
    bitbuffer.extract_bytes(0, start_pos, msg, msg_bytes * 8)
    sensor_id = (BF_GET(msg[4], 0, 4) << 2) | BF_GET(msg[5], 6, 2)
    no_ext_sensor = CHECK_BIT(msg[5], 4)
    battery_low = CHECK_BIT(msg[5], 3)
    measurements = BF_GET(msg[5], 0, 3)
    # Check message integrity
    expected_bytes = 6 + measurements * 2 + 1
    if msg_bytes >= expected_bytes:  # did we get shorted?
        r_crc = msg[expected_bytes - 1]
        c_crc = crc8(msg[4:], 2 + measurements * 2, 0x31, 0x00)
        if r_crc != c_crc:
            decoder.logf(1, "lacrosse_tx31u_decode", "LaCrosse TX31U-IT bad CRC: calculated %02x, received %02x",
                         c_crc, r_crc)
            return DECODE_FAIL_MIC
    else:
        decoder.logf(1, "lacrosse_tx31u_decode", "Packet truncated: received %d bytes, expected %d bytes", msg_bytes,
                     expected_bytes)
        return DECODE_ABORT_LENGTH
    # what we know from the header
    data = data_make(
        "model", "", DATA_STRING, "LaCrosse-TX31UIT",
        "id", "", DATA_INT, sensor_id,
        "battery_ok", "Battery", DATA_INT, int(not battery_low))
    # decode each measurement we get and append them.
    TEMP, HUMIDITY, RAIN, WIND_AVG, WIND_MAX = range(5)
    for m in range(measurements):
        type_ = BF_GET(msg[6 + m * 2], 4, 4)
        nib1 = BF_GET(msg[6 + m * 2], 0, 4)
        nib2 = BF_GET(msg[7 + m * 2], 4, 4)
        nib3 = BF_GET(msg[7 + m * 2], 0, 4)
        if type_ == TEMP:
            temp_c = f32(f32((10 * nib1 + nib2) + f32(f32(0.1) * nib3)) - 40.0)  # BCD offset 40 deg C
            data = data_dbl(data, "temperature_C", "Temperature", "%.1f C", temp_c)
        elif type_ == HUMIDITY:
            humidity = 100 * nib1 + 10 * nib2 + nib3  # BCD %
            data = data_int(data, "humidity", "Humidity", "%u %%", humidity)
        elif type_ == RAIN:
            raw_rain = (nib1 << 8) + (nib2 << 4) + nib3  # count of contact closures
            if not no_ext_sensor and raw_rain > 0:  # most of these do not have rain gauges
                data = data_int(data, "rain", "raw_rain", "%03x", raw_rain)
        elif type_ == WIND_AVG:
            if not no_ext_sensor:
                wind_dir = f32(nib1 * f32(22.5))  # compass direction in degrees
                wind_avg = f32(f32(((nib2 << 4) + nib3) * f32(0.1)) * f32(3.6))  # decimal m/sec -> km/h
                data = data_dbl(data, "wind_dir_deg", "Wind direction", "%.1f", wind_dir)
                data = data_dbl(data, "wind_avg_km_h", "Wind speed", "%.1f km/h", wind_avg)
        elif type_ == WIND_MAX:
            wind_input_lost = CHECK_BIT(nib1, 0)  # a sensor was attached, but now not detected
            if not no_ext_sensor and not wind_input_lost:
                wind_max = f32(f32(((nib2 << 4) + nib3) * f32(0.1)) * f32(3.6))
                data = data_dbl(data, "wind_max_km_h", "Wind gust", "%.1f km/h", wind_max)
        else:
            decoder.logf(1, "lacrosse_tx31u_decode", "LaCrosse TX31U-IT unknown sensor type %d", type_)
    data = data_str(data, "mic", "Integrity", None, "CRC")
    decoder.output_data(data)
    return 1
