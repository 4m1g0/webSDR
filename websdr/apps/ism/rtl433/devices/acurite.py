"""Acurite weather stations and sensors.

Ported from rtl_433 src/devices/acurite.c (GPL-2.0-or-later), Copyright (C) 2015 Benjamin Larsson, Jens Jensen,
Ben Gamari, Jonathan Anderson, Andrew Fournier, Jacob Kraus (and the other acurite.c contributors).

All the devices of acurite.c: ``acurite_rain_896``, ``acurite_th``, ``acurite_txr`` (tower, 1190, 515, 6045M, 3n1,
5n1, 899, Atlas, Optimus), ``acurite_986``, ``acurite_985``, ``acurite_606``, ``acurite_00275rm`` and ``acurite_590tx``.
"""
from ..bit_util import (add_bytes, crc8le, crc16lsb, f32, lfsr_digest8, parity_bytes, reverse8, s16, s8)
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM, OOK_PULSE_PWM)
from ..output import data_dbl, data_hex, data_int, data_make
from ..registry import device

ACURITE_515_BYTELEN = 6
ACURITE_TXR_BYTELEN = 7
ACURITE_1190_BYTELEN = 7
ACURITE_3N1_BYTELEN = 8
ACURITE_5N1_BYTELEN = 8
ACURITE_899_BYTELEN = 8
ACURITE_ATLAS_BYTELEN = 8
ACURITE_6045_BYTELEN = 9
ACURITE_ATLAS_LTNG_BYTELEN = 10
ACURITE_OPTIMUS_BYTELEN = 10

ACURITE_MSGTYPE_1190_DETECTOR = 0x01
ACURITE_MSGTYPE_TOWER_SENSOR = 0x04
ACURITE_MSGTYPE_ATLAS_WNDSPD_TEMP_HUM = 0x05
ACURITE_MSGTYPE_ATLAS_WNDSPD_RAIN = 0x06
ACURITE_MSGTYPE_ATLAS_WNDSPD_UV_LUX = 0x07
ACURITE_MSGTYPE_515_REFRIGERATOR = 0x08
ACURITE_MSGTYPE_515_FREEZER = 0x09
ACURITE_MSGTYPE_3N1_WINDSPEED_TEMP_HUMIDITY = 0x20
ACURITE_MSGTYPE_ATLAS_WNDSPD_TEMP_HUM_LTNG = 0x25
ACURITE_MSGTYPE_ATLAS_WNDSPD_RAIN_LTNG = 0x26
ACURITE_MSGTYPE_ATLAS_WNDSPD_UV_LUX_LTNG = 0x27
ACURITE_MSGTYPE_6045M = 0x2f
ACURITE_MSGTYPE_899_RAINFALL = 0x30
ACURITE_MSGTYPE_5N1_WINDSPEED_WINDDIR_RAINFALL = 0x31
ACURITE_MSGTYPE_5N1_WINDSPEED_TEMP_HUMIDITY = 0x38
ACURITE_MSGTYPE_OPTIMUS_WIND_RAIN = 0x3a
ACURITE_MSGTYPE_OPTIMUS_TEMP_HUM = 0x3b

_KNOWN_MSGTYPES = frozenset([
    ACURITE_MSGTYPE_1190_DETECTOR, ACURITE_MSGTYPE_TOWER_SENSOR, ACURITE_MSGTYPE_6045M,
    ACURITE_MSGTYPE_5N1_WINDSPEED_WINDDIR_RAINFALL, ACURITE_MSGTYPE_5N1_WINDSPEED_TEMP_HUMIDITY,
    ACURITE_MSGTYPE_OPTIMUS_WIND_RAIN, ACURITE_MSGTYPE_OPTIMUS_TEMP_HUM, ACURITE_MSGTYPE_ATLAS_WNDSPD_TEMP_HUM,
    ACURITE_MSGTYPE_ATLAS_WNDSPD_RAIN, ACURITE_MSGTYPE_ATLAS_WNDSPD_UV_LUX,
    ACURITE_MSGTYPE_ATLAS_WNDSPD_TEMP_HUM_LTNG, ACURITE_MSGTYPE_ATLAS_WNDSPD_RAIN_LTNG,
    ACURITE_MSGTYPE_ATLAS_WNDSPD_UV_LUX_LTNG, ACURITE_MSGTYPE_515_REFRIGERATOR, ACURITE_MSGTYPE_515_FREEZER,
    ACURITE_MSGTYPE_3N1_WINDSPEED_TEMP_HUMIDITY, ACURITE_MSGTYPE_899_RAINFALL])


# Wind direction of the 5n1 (units of 22.5 degrees), matches the acu-link internet bridge values
acurite_5n1_winddirections = (14, 11, 13, 12, 15, 10, 0, 9, 3, 6, 4, 5, 2, 7, 1, 8)


def acurite_getChannel(byte):
    channel_strs = ("C", "E", "B", "A")  # 'E' stands for error
    return channel_strs[(byte & 0xC0) >> 6]


@device(key="acurite_rain_896", name="Acurite 896 Rain Gauge", modulation=OOK_PULSE_PPM, short_width=1000,
        long_width=2000, gap_limit=3500, reset_limit=5000,
        priority=10,  # Eliminate false positives by letting oregon scientific v1 protocol go earlier
        fields=["model", "id", "rain_mm"])
def acurite_rain_896_decode(decoder, bitbuffer):
    """Acurite 896 rain gauge."""
    b = bitbuffer.bb[0]
    if bitbuffer.bits_per_row[0] < 24:
        return DECODE_ABORT_LENGTH
    if bitbuffer.count_repeats(0, 0) < 10:
        return DECODE_ABORT_EARLY  # likely Oregon V1, not AcuRite
    if b[0] == 0 or b[1] == 0 or b[2] == 0 or b[3] != 0 or b[4] != 0:
        return DECODE_ABORT_EARLY
    id_ = b[0]
    total_rain = float(((b[1] & 0xf) << 8) | b[2])
    total_rain *= 0.5  # Sensor reports number of bucket tips. Each bucket tip is .5mm
    decoder.logf(2, "acurite_rain_896_decode", "Total Rain is %.1fmm", total_rain)
    decoder.log_bitrow(2, "acurite_rain_896_decode", b, bitbuffer.bits_per_row[0], "Raw Message ")
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Acurite-Rain",
        "id", "", DATA_INT, id_,
        "rain_mm", "Total Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, total_rain))
    return 1


@device(key="acurite_th", name="Acurite 609TXC Temperature and Humidity Sensor", modulation=OOK_PULSE_PPM,
        short_width=1000, long_width=2000, gap_limit=3000, reset_limit=10000,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "status", "mic"])
def acurite_th_decode(decoder, bitbuffer):
    """Acurite 609 Temperature and Humidity Sensor. 5 byte messages: II ST TT HH CC."""
    valid = 0
    result = 0
    for brow in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[brow] != 40:
            result = DECODE_ABORT_LENGTH
            continue
        bb = bitbuffer.bb[brow]
        cksum = bb[0] + bb[1] + bb[2] + bb[3]
        if cksum == 0 or (cksum & 0xff) != bb[4]:
            result = DECODE_FAIL_MIC
            continue
        temp_raw = s16(((bb[1] & 0x0f) << 12) | (bb[2] << 4))
        tempc = f32((temp_raw >> 4) * f32(0.1))
        id_ = bb[0]
        status = (bb[1] & 0xf0) >> 4
        battery_low = status & 0x8
        humidity = bb[3]
        if humidity > 100:
            decoder.logf(1, "acurite_th_decode", "609txc 0x%04X: invalid humidity: %d %%rH", id_, humidity)
            return DECODE_FAIL_SANITY
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Acurite-609TXC",
            "id", "", DATA_INT, id_,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, tempc,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "status", "", DATA_INT, status,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        valid += 1
    if valid:
        return 1
    return result


def acurite_6045_decode(decoder, bitbuffer, row):
    """Acurite 06045m lightning sensor (message type 0x2f, 9 bytes)."""
    fn = "acurite_6045_decode"
    exception = 0
    browlen = (bitbuffer.bits_per_row[row] + 7) // 8
    bb = bitbuffer.bb[row]
    channel_str = acurite_getChannel(bb[0])  # same as TXR
    sensor_id = ((bb[0] & 0x3f) << 8) | bb[1]  # same as TXR
    battery_low = (bb[2] & 0x40) == 0
    humidity = bb[3] & 0x7f  # 1-99 %rH, same as TXR
    if humidity > 100:
        decoder.logf(1, fn, "6045m 0x%04X Ch %s : invalid humidity: %d %%rH", sensor_id, channel_str, humidity)
        return DECODE_FAIL_SANITY
    active = (bb[4] & 0x40) == 0x40  # Sensor is actively listening for strikes

    # 12 bits of temperature after removing parity and status bits, 1/10 degree Fahrenheit, offset 1480
    temp_raw = ((bb[4] & 0x1F) << 7) | (bb[5] & 0x7F)
    tempf = f32((temp_raw - 1480) * f32(0.1))
    if tempf < -40.0 or tempf > 158.0:
        decoder.logf(1, fn, "6045m 0x%04X Ch %s, invalid temperature: %0.1f F", sensor_id, channel_str, tempf)
        return DECODE_FAIL_SANITY

    # flag if bits 13/14 of temperature are ever non-zero so they can be investigated
    if temp_raw & 0x3000:
        exception += 1

    # Strike count is 8 bits, LSB in following byte
    strike_count = ((bb[6] & 0x7f) << 1) | ((bb[7] & 0x40) >> 6)
    strike_distance = bb[7] & 0x1f
    rfi_detect = (bb[7] & 0x20) == 0x20
    if (bb[4] & 0x20) != 0:  # unknown status bits, always off
        exception += 1

    data = data_make(
        "model", "", DATA_STRING, "Acurite-6045M",
        "id", "", DATA_INT, sensor_id,
        "channel", "", DATA_STRING, channel_str,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, tempf,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "strike_count", "Strike Count", DATA_INT, strike_count,
        "storm_dist", "Storm Distance", DATA_INT, strike_distance,
        "active", "Active Mode", DATA_INT, int(active),
        "rfi", "RFI Detect", DATA_INT, int(rfi_detect),
        "exception", "Data Exception", DATA_INT, exception)
    data = data_hex(data, "raw_msg", "Raw Message", None, bb, min(browlen, 15))
    decoder.output_data(data)
    return 1


def acurite_899_decode(decoder, bitbuffer, bb):
    """Acurite 899 rain gauge (message type 0x30)."""
    # MIC (checksum, parity) validated in calling function
    sensor_id = ((bb[0] & 0x3f) << 8) | bb[1]
    battery_low = (bb[2] & 0x40) == 0
    # channel output isn't consistent with the rest of the family (00 = A, 01 = B, 10 = C), kept as in C
    channel = bb[0] >> 6
    # one tip is 0.01 inch, i.e. 0.254 mm
    raincounter = ((bb[5] & 0x7f) << 7) | (bb[6] & 0x7f)
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Acurite-Rain899",
        "id", "", DATA_INT, sensor_id,
        "channel", "", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "rain_mm", "Rainfall Accumulation", DATA_FORMAT, "%.2f mm", DATA_DOUBLE, raincounter * 0.254,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


def acurite_3n1_decode(decoder, bitbuffer, bb):
    """Acurite 3n1 weather station (message type 0x20)."""
    fn = "acurite_3n1_decode"
    channel_str = acurite_getChannel(bb[0])
    sensor_id = ((bb[0] & 0x3f) << 8) | bb[1]  # 3n1 sensor ID is 14 bits
    message_type = bb[2] & 0x3f
    if channel_str[0] == "E":
        decoder.logf(1, fn, "bad channel Ch %s, msg type 0x%02x", channel_str, message_type)
        return DECODE_FAIL_SANITY
    # sequence_num was copied from 5n1 and overlaps the ID bits, kept for compatibility
    sequence_num = (bb[0] & 0x30) >> 4
    battery_low = (bb[2] & 0x40) == 0
    humidity = bb[3] & 0x7f  # 1-99 %rH
    if humidity > 100:
        decoder.logf(1, fn, "3n1 0x%04X Ch %s : invalid humidity: %d %%rH", sensor_id, channel_str, humidity)
        return DECODE_FAIL_SANITY

    # note the 3n1 seems to have one more high bit than 5n1
    temp_raw = (bb[4] & 0x1F) << 7 | (bb[5] & 0x7F)
    tempf = f32((temp_raw - 1480) * f32(0.1))  # regression yields (rawtemp-1480)*0.1
    if tempf < -40.0 or tempf > 158.0:
        decoder.logf(1, fn, "3n1 0x%04X Ch %s, invalid temperature: %0.1f F", sensor_id, channel_str, tempf)
        return DECODE_FAIL_SANITY

    wind_speed_mph = float(bb[6] & 0x7f)  # seems to be plain MPH
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Acurite-3n1",
        "message_type", "", DATA_INT, message_type,
        "id", "", DATA_FORMAT, "0x%02X", DATA_INT, sensor_id,
        "channel", "", DATA_STRING, channel_str,
        "sequence_num", "", DATA_INT, sequence_num,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "wind_avg_mi_h", "Wind Speed", DATA_FORMAT, "%.1f mi/h", DATA_DOUBLE, wind_speed_mph,
        "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, tempf,
        "humidity", "", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


def acurite_5n1_decode(decoder, bitbuffer, bb):
    """Acurite 5n1 weather station (message types 0x31 and 0x38)."""
    fn = "acurite_5n1_decode"
    channel_str = acurite_getChannel(bb[0])
    sensor_id = ((bb[0] & 0x0f) << 8) | bb[1]
    sequence_num = (bb[0] & 0x30) >> 4
    battery_low = (bb[2] & 0x40) == 0
    message_type = bb[2] & 0x3f

    # Wind raw number is cup rotations per 4 seconds, 8 bits give a range of 0 - 212 KPH
    wind_speed_raw = ((bb[3] & 0x1F) << 3) | ((bb[4] & 0x70) >> 4)
    wind_speed_kph = 0.0
    if wind_speed_raw > 0:
        wind_speed_kph = f32(f32(wind_speed_raw * f32(0.8278)) + f32(1.0))

    if message_type == ACURITE_MSGTYPE_5N1_WINDSPEED_WINDDIR_RAINFALL:
        # Wind speed, wind direction, and rain fall
        wind_dir = f32(acurite_5n1_winddirections[bb[4] & 0x0f] * f32(22.5))
        # range: 0 to 99.99 in, 0.01 inch increments, accumulated
        raincounter = ((bb[5] & 0x7f) << 7) | (bb[6] & 0x7F)
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Acurite-5n1",
            "message_type", "", DATA_INT, message_type,
            "id", "", DATA_INT, sensor_id,
            "channel", "", DATA_STRING, channel_str,
            "sequence_num", "", DATA_INT, sequence_num,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "wind_avg_km_h", "Wind Speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, wind_speed_kph,
            "wind_dir_deg", "", DATA_FORMAT, "%.1f", DATA_DOUBLE, wind_dir,
            "rain_in", "Rainfall Accumulation", DATA_FORMAT, "%.2f in", DATA_DOUBLE, f32(raincounter * f32(0.01)),
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    elif message_type == ACURITE_MSGTYPE_5N1_WINDSPEED_TEMP_HUMIDITY:
        # Wind speed, temperature and humidity, range -40 to 158 F
        temp_raw = (bb[4] & 0x0F) << 7 | (bb[5] & 0x7F)
        tempf = f32((temp_raw - 400) * f32(0.1))
        if tempf < -40.0 or tempf > 158.0:
            decoder.logf(1, fn, "5n1 0x%04X Ch %s, invalid temperature: %0.1f F", sensor_id, channel_str, tempf)
            return DECODE_FAIL_SANITY
        humidity = bb[6] & 0x7f  # 1-99 %rH
        if humidity > 100:
            decoder.logf(1, fn, "5n1 0x%04X Ch %s : invalid humidity: %d %%rH", sensor_id, channel_str, humidity)
            return DECODE_FAIL_SANITY
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Acurite-5n1",
            "message_type", "", DATA_INT, message_type,
            "id", "", DATA_INT, sensor_id,
            "channel", "", DATA_STRING, channel_str,
            "sequence_num", "", DATA_INT, sequence_num,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "wind_avg_km_h", "wind_speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, wind_speed_kph,
            "temperature_F", "temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, tempf,
            "humidity", "", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    else:
        decoder.logf(1, fn, "unknown message type 0x02%x", message_type)
        return DECODE_FAIL_SANITY
    return 1  # If we got here 1 valid message was output


def acurite_atlas_decode(decoder, bitbuffer, row):
    """Acurite Atlas weather and lightning sensor (message types 0x05-0x07 and 0x25-0x27)."""
    fn = "acurite_atlas_decode"
    exception = 0
    browlen = (bitbuffer.bits_per_row[row] + 7) // 8
    bb = bitbuffer.bb[row]
    message_type = bb[2] & 0x3f
    sensor_id = ((bb[0] & 0x03) << 8) | bb[1]
    channel_str = acurite_getChannel(bb[0])

    # The sensor sends the same data three times, bits 2,3 of byte 0 tell which copy it is
    sequence_num = (bb[0] & 0x0c) >> 2
    battery_low = (bb[2] & 0x40) == 0  # Battery status is the 7th bit 0x40. 1 = normal, 0 = low

    # Wind speed is 8-bits raw MPH, spec is 0-200 MPH
    wind_speed_mph = float(((bb[3] & 0x7F) << 1) | ((bb[4] & 0x40) >> 6))
    if wind_speed_mph > 200:
        decoder.logf(1, fn, "Atlas 0x%04X Ch %s, invalid wind speed: %.1f MPH", sensor_id, channel_str,
                     wind_speed_mph)
        return DECODE_FAIL_SANITY

    data = data_make(
        "model", "", DATA_STRING, "Acurite-Atlas",
        "id", "", DATA_INT, sensor_id,
        "channel", "", DATA_STRING, channel_str,
        "sequence_num", "", DATA_INT, sequence_num,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "message_type", "", DATA_INT, message_type,
        "wind_avg_mi_h", "Wind Speed", DATA_FORMAT, "%.1f mi/h", DATA_DOUBLE, wind_speed_mph)

    if message_type in (ACURITE_MSGTYPE_ATLAS_WNDSPD_TEMP_HUM, ACURITE_MSGTYPE_ATLAS_WNDSPD_TEMP_HUM_LTNG):
        # Wind speed, temperature and humidity. 13 bits for temperature but only 11 needed.
        temp_raw = (bb[4] & 0x0F) << 7 | (bb[5] & 0x7F)
        if (bb[4] & 0x30) != 0:
            exception += 1
        tempf = f32((temp_raw - 400) * f32(0.1))
        if tempf < -40.0 or tempf > 158.0:
            decoder.logf(1, fn, "Atlas 0x%04X Ch %s, invalid temperature: %0.1f F", sensor_id, channel_str, tempf)
            return DECODE_FAIL_SANITY
        humidity = bb[6] & 0x7f
        if humidity > 100:
            decoder.logf(1, fn, "0x%04X Ch %s : Impossible humidity: %d %%rH", sensor_id, channel_str, humidity)
            return DECODE_FAIL_SANITY
        if humidity == 0:
            exception += 1
        data = data_dbl(data, "temperature_F", "Temperature", "%.1f F", tempf)
        data = data_int(data, "humidity", "", "%u %%", humidity)

    if message_type in (ACURITE_MSGTYPE_ATLAS_WNDSPD_RAIN, ACURITE_MSGTYPE_ATLAS_WNDSPD_RAIN_LTNG):
        # Wind speed, wind direction, and rain fall
        wind_dir = float(((bb[4] & 0x1f) << 5) | ((bb[5] & 0x7c) >> 2))
        if (bb[4] & 0x30) != 0:
            exception += 1
        if wind_dir > 360:
            decoder.logf(1, fn, "Atlas 0x%04X Ch %s, invalid wind direction: %0.1fF", sensor_id, channel_str,
                         wind_dir)
            return DECODE_FAIL_SANITY
        # range: 0 to 5.11 in, 0.01 inch increments, accumulated, 9 bits
        raincounter = ((bb[5] & 0x03) << 7) | (bb[6] & 0x7F)
        data = data_dbl(data, "wind_dir_deg", "", "%.1f", wind_dir)
        data = data_dbl(data, "rain_in", "Rainfall Accumulation", "%.2f in", f32(raincounter * f32(0.01)))

    if message_type in (ACURITE_MSGTYPE_ATLAS_WNDSPD_UV_LUX, ACURITE_MSGTYPE_ATLAS_WNDSPD_UV_LUX_LTNG):
        # Wind speed, UV Index, Light Intensity, and optionally Lightning
        uv = bb[4] & 0x0f
        lux = ((bb[5] & 0x7f) << 7) | (bb[6] & 0x7F)  # 14 bits are available (0-16,383)
        if lux > 12000:
            decoder.logf(1, fn, "Atlas 0x%04X Ch %s, invalid lux %d", sensor_id, channel_str, lux)
            return DECODE_FAIL_SANITY
        data = data_dbl(data, "uvi", "UV Index", "%.0f", uv)
        data = data_int(data, "lux", "", None, lux * 10)

    if message_type in (ACURITE_MSGTYPE_ATLAS_WNDSPD_TEMP_HUM_LTNG, ACURITE_MSGTYPE_ATLAS_WNDSPD_RAIN_LTNG,
                        ACURITE_MSGTYPE_ATLAS_WNDSPD_UV_LUX_LTNG):
        strike_count = ((bb[7] & 0x7f) << 2) | ((bb[8] & 0x60) >> 5)
        strike_distance = bb[8] & 0x1f
        data = data_int(data, "strike_count", "", None, strike_count)
        data = data_int(data, "strike_distance", "", None, strike_distance)

    data = data_int(data, "exception", "Data Exception", None, exception)
    data = data_hex(data, "raw_msg", "Raw Message", None, bb, min(browlen, 15))
    decoder.output_data(data)
    return 1  # one valid message decoded


def acurite_tower_decode(decoder, bitbuffer, bb):
    """Acurite 592TXR Temperature Humidity sensor decoder (also 592TX without humidity), message type 0x04.

    | CCII IIII | IIII IIII | pB00 0100 | pHHH HHHH | p??T TTTT | pTTT TTTT | KKKK KKKK |"""
    # MIC (checksum, parity) validated in calling function
    exception = 0
    channel_str = acurite_getChannel(bb[0])
    sensor_id = ((bb[0] & 0x3f) << 8) | bb[1]
    battery_low = (bb[2] & 0x40) == 0

    # Spec is relative humidity 1-99%. Allowing value of 0, very low battery or broken sensor can return 0% or 1%
    humidity = bb[3] & 0x7f
    if humidity > 100 and humidity != 127:
        decoder.logf(1, "acurite_tower_decode", "0x%04X Ch %s : invalid humidity: %d %%rH", sensor_id, channel_str,
                     humidity)
        return DECODE_FAIL_SANITY

    # temperature encoding used by "tower" sensors 592txr: 14 bits available after removing both parity bits.
    temp_raw = ((bb[4] & 0x7F) << 7) | (bb[5] & 0x7F)
    tempc = f32((temp_raw - 1000) * f32(0.1))
    if tempc < -40 or tempc > 70:
        decoder.logf(1, "acurite_tower_decode", "0x%04X Ch %s : invalid temperature: %0.2f C", sensor_id,
                     channel_str, tempc)
        return DECODE_FAIL_SANITY

    # flag if bits 12-14 of temperature are ever non-zero so they can be investigated for other possible information
    if (temp_raw & 0x3800) != 0:
        exception += 1

    data = data_make(
        "model", "", DATA_STRING, "Acurite-Tower",
        "id", "", DATA_INT, sensor_id,
        "channel", "", DATA_STRING, channel_str,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, tempc,
        "humidity", "Humidity", DATA_COND, humidity != 127, DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CHECKSUM")
    if exception:
        # Add exception and raw message bytes to message to enable later analysis of unexpected data
        data = data_int(data, "exception", "Data Exception", None, exception)
        data = data_hex(data, "raw_msg", "Raw Message", None, bb, ACURITE_TXR_BYTELEN)
    decoder.output_data(data)
    return 1


def acurite_1190_decode(decoder, bitbuffer, bb):
    """Acurite 1190/1192 leak detector (message type 0x01)."""
    channel_str = acurite_getChannel(bb[0])
    sensor_id = ((bb[0] & 0x3f) << 8) | bb[1]
    battery_low = (bb[2] & 0x40) == 0  # 1 = normal, 0 = low
    is_wet = (bb[3] & 0x10) >> 4  # Leak indicator bit is the 5th bit of byte 3. 1 = wet, 0 = dry
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Acurite-Leak",
        "id", "", DATA_INT, sensor_id,
        "channel", "", DATA_STRING, channel_str,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "leak_detected", "Leak", DATA_INT, is_wet,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


def acurite_515_decode(decoder, bitbuffer, bb):
    """Acurite 515 refrigerator/freezer sensors (message types 0x08, 0x09)."""
    fn = "acurite_515_decode"
    exception = 0
    message_type = bb[2] & 0x3f
    channel_str = acurite_getChannel(bb[0])
    if message_type == ACURITE_MSGTYPE_515_REFRIGERATOR:
        channel_type_str = channel_str[0] + "R"
    elif message_type == ACURITE_MSGTYPE_515_FREEZER:
        channel_type_str = channel_str[0] + "F"
    else:
        decoder.logf(1, fn, "unknown message type 0x02%x", message_type)
        return DECODE_FAIL_SANITY

    # The sensor ID changes on each power-up of the sensor.
    sensor_id = ((bb[0] & 0x3f) << 8) | bb[1]
    # temperature encoding 14 bits after removing both parity bits, offset 1480
    temp_raw = ((bb[3] & 0x7F) << 7) | (bb[4] & 0x7F)
    tempf = f32((temp_raw - 1480) * f32(0.1))
    if tempf < -40.0 or tempf > 158.0:
        decoder.logf(1, fn, "515 0x%04X Ch %s, invalid temperature: %0.1f F", sensor_id, channel_str, tempf)
        return DECODE_FAIL_SANITY
    if (temp_raw & 0x3000) != 0:  # flag if bits 13 - 14 of temperature are ever non-zero
        exception += 1
    battery_low = (bb[2] & 0x40) == 0

    data = data_make(
        "model", "", DATA_STRING, "Acurite-515",
        "id", "", DATA_INT, sensor_id,
        "channel", "", DATA_STRING, channel_type_str,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, tempf,
        "mic", "Integrity", DATA_STRING, "CHECKSUM")
    if exception:
        data = data_int(data, "exception", "Data Exception", None, exception)
        data = data_hex(data, "raw_msg", "Raw Message", None, bb, ACURITE_515_BYTELEN)
    decoder.output_data(data)
    return 1


def acurite_optimus_decode(decoder, bitbuffer, bb):
    """AcuRite Optimus 6-in-1 (06188M) weather station, message types 0x3a / 0x3b (already inverted)."""
    fn = "acurite_optimus_decode"
    channel_str = acurite_getChannel(bb[0])
    sensor_id = ((bb[0] & 0x0f) << 8) | bb[1]
    sequence_num = (bb[0] & 0x30) >> 4
    battery_low = (bb[2] & 0x40) == 0
    message_type = bb[2] & 0x3f

    # Wind speed - Atlas-style: 8 bits in bb[3][6:0] and bb[4][6]
    wind_speed_mph = float(((bb[3] & 0x7F) << 1) | ((bb[4] & 0x40) >> 6))
    if wind_speed_mph > 200:
        decoder.logf(1, fn, "Optimus 0x%04X Ch %s, invalid wind speed: %.1f MPH", sensor_id, channel_str,
                     wind_speed_mph)
        return DECODE_FAIL_SANITY
    wind_speed_kmh = f32(wind_speed_mph * f32(1.609344))

    data = data_make(
        "model", "", DATA_STRING, "Acurite-Optimus",
        "id", "", DATA_INT, sensor_id,
        "channel", "", DATA_STRING, channel_str,
        "sequence_num", "", DATA_INT, sequence_num,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "wind_avg_mi_h", "Wind Speed", DATA_FORMAT, "%.1f mi/h", DATA_DOUBLE, wind_speed_mph,
        "wind_avg_km_h", "Wind Speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, wind_speed_kmh)

    if message_type == ACURITE_MSGTYPE_OPTIMUS_TEMP_HUM:
        temp_raw = (bb[4] & 0x0F) << 7 | (bb[5] & 0x7F)
        tempf = f32((temp_raw - 400) * f32(0.1))
        if tempf < -40.0 or tempf > 158.0:
            decoder.logf(1, fn, "Optimus 0x%04X Ch %s, invalid temperature: %0.1f F", sensor_id, channel_str, tempf)
            return DECODE_FAIL_SANITY
        humidity = bb[6] & 0x7f
        if humidity > 100:
            decoder.logf(1, fn, "Optimus 0x%04X Ch %s, invalid humidity: %d %%rH", sensor_id, channel_str, humidity)
            return DECODE_FAIL_SANITY
        data = data_dbl(data, "temperature_F", "Temperature", "%.1f F", tempf)
        data = data_int(data, "humidity", "", "%u %%", humidity)
    elif message_type == ACURITE_MSGTYPE_OPTIMUS_WIND_RAIN:
        wind_dir = f32(acurite_5n1_winddirections[bb[4] & 0x0f] * f32(22.5))
        raincounter = ((bb[5] & 0x03) << 7) | (bb[6] & 0x7F)
        rain_in = f32(raincounter * f32(0.01))
        data = data_dbl(data, "wind_dir_deg", "", "%.1f", wind_dir)
        data = data_dbl(data, "rain_in", "Rainfall Accumulation", "%.2f in", rain_in)

    data = data_hex(data, "raw_msg", "Raw Message", None, bb, ACURITE_OPTIMUS_BYTELEN)
    decoder.output_data(data)
    return 1


def acurite_txr_check(decoder, bb, browlen, explen, check_chan):
    # Currently shortest Acurite "TXR" message is 6 bytes
    if browlen < 6:
        return DECODE_ABORT_LENGTH
    if browlen < explen:
        decoder.log_bitrow(1, "acurite_txr_check", bb, browlen * 8, "wrong length for msg type")
        return DECODE_ABORT_LENGTH

    # 8 bit checksum in the last byte
    if (add_bytes(bb, explen - 1) & 0xff) != bb[explen - 1]:
        decoder.log_bitrow(1, "acurite_txr_check", bb, browlen * 8, "bad checksum")
        return DECODE_FAIL_MIC

    # Verify parity bits: bytes 2 ... n-1 should all have even parity (ID bytes and checksum byte: no parity)
    if parity_bytes(bb[2:], explen - 3):
        decoder.log_bitrow(1, "acurite_txr_check", bb, browlen * 8, "bad parity")
        return DECODE_FAIL_MIC

    # All of these devices have channel (A, B, C) in two bits (mask 0c0) of byte 0
    # 00: C, 10: B, 11: A, (01 aka 'E' is invalid). Don't check for 899 Rainfall, the channel numbering is different
    channel_str = acurite_getChannel(bb[0])
    if check_chan and channel_str == "E":
        decoder.logf(1, "acurite_txr_check", "bad channel Ch %s, msg type 0x%02x, msg len %d", channel_str,
                     bb[2] & 0x3f, browlen)
        return DECODE_FAIL_SANITY
    return 0


@device(key="acurite_txr",
        name="Acurite 592TXR temp/humidity, 592TX temp, 5n1, 3n1, Atlas weather station, 515 fridge/freezer, "
             "6045 lightning, 899 rain, 1190/1192 leak",
        modulation=OOK_PULSE_PWM, short_width=220, long_width=408, sync_width=620, gap_limit=500, reset_limit=4000,
        fields=["model", "message_type", "id", "channel", "sequence_num", "battery_ok", "leak_detected",
                "temperature_C", "temperature_F", "humidity", "wind_avg_mi_h", "wind_avg_km_h", "wind_dir_deg",
                "rain_in", "rain_mm", "storm_dist", "strike_count", "strike_distance", "uvi", "lux", "active",
                "exception", "raw_msg", "rfi", "mic"])
def acurite_txr_decode(decoder, bitbuffer):
    """Acurite weather stations, tower and related sensors (message type in the lower 6 bits of byte 2)."""
    decoded = 0
    error_ret = 0
    fn = "acurite_txr_decode"

    bitbuffer.invert()

    for brow in range(bitbuffer.num_rows):
        row_bit_cnt = bitbuffer.bits_per_row[brow]
        browlen = row_bit_cnt // 8  # assumption: safe to round down, extra bits are spurious
        bb = bitbuffer.bb[brow]

        # Known messages in this family are between 6 and 10 bytes
        if browlen < 6:
            continue  # quietly skip short rows
        # Currently known longest message is 10 bytes (Atlas with lightning sensor)
        if browlen > 10:
            decoder.logf(2, fn, "Skipping wrong len row %u bits %u, bytes %d", brow, row_bit_cnt, browlen)
            error_ret = DECODE_ABORT_LENGTH
            continue

        # quietly ignore rows of zeros (ID, msg type, checksum)
        if bb[0] == 0 and bb[1] == 0 and bb[2] == 0 and bb[browlen - 1] == 0:
            continue

        # acurite sensors with a common format have a message type in the lower 6 bits of the 3rd byte.
        message_type = bb[2] & 0x3f
        if message_type not in _KNOWN_MSGTYPES:
            decoder.log_bitrow(1, fn, bb, row_bit_cnt, "Unknown message type")
            error_ret = DECODE_FAIL_SANITY
            continue

        # Check message type and dispatch to appropriate decoders
        # NOTE: since we are processing each row, do not return until all rows have been processed
        if message_type == ACURITE_MSGTYPE_TOWER_SENSOR:
            ret = acurite_txr_check(decoder, bb, browlen, ACURITE_TXR_BYTELEN, 1)
            if ret != 0:
                error_ret = ret
            else:
                ret = acurite_tower_decode(decoder, bitbuffer, bb)
                if ret > 0:
                    decoded += ret
                elif ret < 0:
                    error_ret = ret

        if message_type == ACURITE_MSGTYPE_1190_DETECTOR:
            ret = acurite_txr_check(decoder, bb, browlen, ACURITE_1190_BYTELEN, 1)
            if ret != 0:
                error_ret = ret
            else:
                ret = acurite_1190_decode(decoder, bitbuffer, bb)
                if ret > 0:
                    decoded += ret
                elif ret < 0:
                    error_ret = ret

        if message_type == ACURITE_MSGTYPE_6045M:
            ret = acurite_txr_check(decoder, bb, browlen, ACURITE_6045_BYTELEN, 1)
            if ret != 0:
                error_ret = ret
            else:
                ret = acurite_6045_decode(decoder, bitbuffer, brow)
                if ret > 0:
                    decoded += ret
                elif ret < 0:
                    error_ret = ret

        if message_type in (ACURITE_MSGTYPE_515_REFRIGERATOR, ACURITE_MSGTYPE_515_FREEZER):
            ret = acurite_txr_check(decoder, bb, browlen, ACURITE_515_BYTELEN, 1)
            if ret != 0:
                error_ret = ret
            else:
                ret = acurite_515_decode(decoder, bitbuffer, bb)
                if ret > 0:
                    decoded += ret
                elif ret < 0:
                    error_ret = ret

        if message_type in (ACURITE_MSGTYPE_5N1_WINDSPEED_TEMP_HUMIDITY,
                            ACURITE_MSGTYPE_5N1_WINDSPEED_WINDDIR_RAINFALL):
            ret = acurite_txr_check(decoder, bb, browlen, ACURITE_5N1_BYTELEN, 1)
            if ret != 0:
                error_ret = ret
            else:
                ret = acurite_5n1_decode(decoder, bitbuffer, bb)
                if ret > 0:
                    decoded += ret
                elif ret < 0:
                    error_ret = ret

        if message_type in (ACURITE_MSGTYPE_OPTIMUS_TEMP_HUM, ACURITE_MSGTYPE_OPTIMUS_WIND_RAIN):
            ret = acurite_txr_check(decoder, bb, browlen, ACURITE_OPTIMUS_BYTELEN, 1)
            if ret != 0:
                error_ret = ret
            else:
                ret = acurite_optimus_decode(decoder, bitbuffer, bb)
                if ret > 0:
                    decoded += ret
                elif ret < 0:
                    error_ret = ret

        if message_type == ACURITE_MSGTYPE_3N1_WINDSPEED_TEMP_HUMIDITY:
            # 3n1 does not seem to use parity checking
            if browlen < ACURITE_3N1_BYTELEN:
                decoder.log_bitrow(1, fn, bb, browlen * 8, "3n1 wrong length")
                error_ret = DECODE_ABORT_LENGTH
                continue
            if (add_bytes(bb, ACURITE_3N1_BYTELEN - 1) & 0xff) != bb[ACURITE_3N1_BYTELEN - 1]:
                decoder.log_bitrow(1, fn, bb, browlen * 8, "bad checksum")
                error_ret = DECODE_FAIL_MIC
                continue
            ret = acurite_3n1_decode(decoder, bitbuffer, bb)
            if ret > 0:
                decoded += ret
            elif ret < 0:
                error_ret = ret

        if message_type == ACURITE_MSGTYPE_899_RAINFALL:
            ret = acurite_txr_check(decoder, bb, browlen, ACURITE_899_BYTELEN, 0)
            if ret != 0:
                error_ret = ret
            else:
                ret = acurite_899_decode(decoder, bitbuffer, bb)
                if ret > 0:
                    decoded += ret
                elif ret < 0:
                    error_ret = ret

        # process Atlas
        if message_type in (ACURITE_MSGTYPE_ATLAS_WNDSPD_TEMP_HUM, ACURITE_MSGTYPE_ATLAS_WNDSPD_RAIN,
                            ACURITE_MSGTYPE_ATLAS_WNDSPD_UV_LUX,
                            ACURITE_MSGTYPE_ATLAS_WNDSPD_TEMP_HUM_LTNG, ACURITE_MSGTYPE_ATLAS_WNDSPD_RAIN_LTNG,
                            ACURITE_MSGTYPE_ATLAS_WNDSPD_UV_LUX_LTNG):
            # without lightning sensor: 8 bytes, with lightning sensor: 10 bytes
            explen = ACURITE_ATLAS_BYTELEN if message_type < 0x20 else ACURITE_ATLAS_LTNG_BYTELEN
            ret = acurite_txr_check(decoder, bb, browlen, explen, 1)
            if ret != 0:
                error_ret = ret
            else:
                ret = acurite_atlas_decode(decoder, bitbuffer, brow)
                if ret > 0:
                    decoded += ret
                elif ret < 0:
                    error_ret = ret

        decoder.logf(2, fn, "stats: row %u, msg type 0x%02x, bytes %d, decoded %d, error %d", brow, message_type,
                     browlen, decoded, error_ret)

    if decoded > 0:
        return decoded
    return error_ret


@device(key="acurite_606", name="Acurite 606TX / Technoline TX960 Temperature Sensor", modulation=OOK_PULSE_PPM,
        short_width=2000, long_width=4000, gap_limit=7000, reset_limit=10000,
        fields=["model", "id", "channel", "battery_ok", "button", "temperature_C", "mic"])
def acurite_606_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(3, 32)  # expected are 6 rows
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] > 33:
        return DECODE_ABORT_LENGTH
    b = bitbuffer.bb[row]

    # reject all blank messages
    if b[0] == 0 and b[1] == 0 and b[2] == 0 and b[3] == 0:
        return DECODE_FAIL_SANITY

    # calculate the checksum and only continue if we have a matching checksum
    chk = lfsr_digest8(b, 3, 0x98, 0xf1)
    if chk != b[3]:
        return DECODE_FAIL_MIC

    sensor_id = b[0]
    battery_ok = (b[1] & 0x80) >> 7
    channel = ((b[1] & 0x30) >> 4) + 1  # Channel A,B,C / 1,2,3
    button = (b[1] & 0x40) >> 6  # SensorTX Button
    temp_raw = s16((b[1] << 12) | (b[2] << 4))
    temp_raw = temp_raw >> 4
    temp_c = f32(temp_raw * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Acurite-606TX",
        "id", "", DATA_INT, sensor_id,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, battery_ok,
        "button", "Button", DATA_INT, button,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


@device(key="acurite_590tx", name="Acurite 590TX Temperature with optional Humidity", modulation=OOK_PULSE_PPM,
        short_width=500, long_width=1500, gap_limit=2000, reset_limit=3500,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "mic"])
def acurite_590tx_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(3, 25)  # expected are min 3 rows
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] > 25:
        return DECODE_ABORT_LENGTH
    b = bitbuffer.bb[row]

    if b[4] != 0:  # last byte should be zero
        return DECODE_FAIL_SANITY
    # reject rows that are mostly zero
    if b[0] == 0 and b[1] == 0 and b[2] == 0 and b[3] == 0:
        return DECODE_FAIL_SANITY

    # parity check: odd parity on bits [0 .. 10], i.e. 8 bytes and another 2 bits.
    parity = b[0]  # parity as byte
    parity = (parity >> 4) ^ (parity & 0xF)  # fold to nibble
    parity = (parity >> 2) ^ (parity & 0x3)  # fold to 2 bits
    parity ^= b[1] >> 6  # add remaining bits
    parity = (parity >> 1) ^ (parity & 0x1)  # fold to 1 bit
    if not parity:
        decoder.log(1, "acurite_590tx_decode", "parity check failed")
        return DECODE_FAIL_MIC

    # the sensor ID - basically a random number that gets reset whenever the battery is removed
    sensor_id = b[0] & 0xFE  # first 6 bits and it changes each time it resets or change the battery
    battery_ok = b[0] & 0x01  # 1=ok, 0=low battery
    # upper 4 bits of byte 1 are parity and channel
    channel = (b[1] >> 4) & 0x03
    # Upper 4 temperature bits are stored in byte 1, lower 8 bits are stored in byte 2
    temp_raw = s16(((b[1] & 0x0F) << 12) | (b[2] << 4))
    temp_raw = temp_raw >> 4  # sign-extend
    temp_c = f32((temp_raw - 500) * f32(0.1))  # a 50 degree offset
    humidity = -1
    if 0 <= temp_raw <= 100:  # NOTE: no other way to differentiate humidity from temperature?
        humidity = temp_raw

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Acurite-590TX",
        "id", "", DATA_INT, sensor_id,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, battery_ok,
        "humidity", "Humidity", DATA_COND, humidity != -1, DATA_INT, humidity,
        "temperature_C", "Temperature", DATA_COND, humidity == -1, DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "PARITY"))
    return 1


@device(key="acurite_986", name="Acurite 986 Refrigerator / Freezer Thermometer", modulation=OOK_PULSE_PPM,
        short_width=520, long_width=880, gap_limit=1280, reset_limit=4000,
        fields=["model", "id", "channel", "battery_ok", "temperature_F", "status", "mic"])
def acurite_986_decode(decoder, bitbuffer):
    """Acurite 00986 Refrigerator / Freezer Thermometer: 5 bytes TT II II SS CC sent LSB first."""
    fn = "acurite_986_decode"
    browlen = 5
    valid_cnt = 0
    result = 0
    for brow in range(bitbuffer.num_rows):
        decoder.logf(2, fn, "row %u bits %u, bytes %d", brow, bitbuffer.bits_per_row[brow], browlen)
        if bitbuffer.bits_per_row[brow] < 39 or bitbuffer.bits_per_row[brow] > 43:
            if bitbuffer.bits_per_row[brow] > 16:
                decoder.log(2, fn, "skipping wrong len")
            result = DECODE_ABORT_LENGTH
            continue
        bb = bitbuffer.bb[brow]

        # Reduce false positives
        if (bb[0] == 0xff and bb[1] == 0xff and bb[2] == 0xff) or (bb[0] == 0x00 and bb[1] == 0x00 and bb[2] == 0x00):
            result = DECODE_ABORT_EARLY
            continue

        # Reverse the bits, msg sent LSB first
        br = bytearray(8)
        for i in range(browlen):
            br[i] = reverse8(bb[i])
        decoder.log_bitrow(1, fn, br, browlen * 8, "reversed")

        tempf = s8(br[0])  # Raw Temp is 8 bit signed Fahrenheit
        sensor_id = (br[1] << 8) + br[2]
        status = br[3]
        sensor_num = (status & 0x01) + 1
        status = status >> 1
        battery_low = (status & 1) == 1

        # By default Sensor 1 is the Freezer, 2 Refrigerator
        sensor_type = "F" if sensor_num == 2 else "R"
        channel_str = "2F" if sensor_num == 2 else "1R"

        crc = br[4]
        crcc = crc8le(br, 4, 0x07, 0)
        if crcc != crc:
            decoder.logf(2, fn, "bad CRC: %02x -", crcc)
            # HACK: the message is often missing the last 1 bit: add it (0x80 as LSB first) and retry CRC.
            if crcc == (crc | 0x80):
                decoder.logf(2, fn, "CRC fix %02x - %02x", crc, crcc)
            else:
                continue  # DECODE_FAIL_MIC

        if tempf & 0x80:
            tempf = s8((tempf & 0x7f) * -1)

        decoder.logf(1, fn, "sensor 0x%04x - %d%c: %d F", sensor_id, sensor_num, sensor_type, tempf)
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Acurite-986",
            "id", "", DATA_INT, sensor_id,
            "channel", "", DATA_STRING, channel_str,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_F", "temperature", DATA_FORMAT, "%f F", DATA_DOUBLE, float(tempf),
            "status", "Status", DATA_INT, status,
            "mic", "Integrity", DATA_STRING, "CRC"))
        valid_cnt += 1

    if valid_cnt:
        return 1
    return result


@device(key="acurite_985", name="Acurite/Chaney 985 Refrigerator / Freezer Thermometer", modulation=OOK_PULSE_PPM,
        short_width=556, long_width=1104, gap_limit=4000, reset_limit=7636, sync_width=2996,
        fields=["model", "id", "channel", "battery_ok", "temperature_F", "status", "mic"])
def acurite_985_decode(decoder, bitbuffer):
    """Acurite/Chaney 00985 Refrigerator / Freezer Thermometer: 7 bytes XX XX TT II II SS CC, LSB first."""
    fn = "acurite_985_decode"
    valid_cnt = 0
    result = 0
    for brow in range(bitbuffer.num_rows):
        bb = bitbuffer.bb[brow]
        bits = bitbuffer.bits_per_row[brow]
        decoder.logf(2, fn, "row %u bits %u", brow, bits)
        if bits < 55 or bits > 59:
            if bits > 16:
                decoder.log(2, fn, "skipping wrong len")
            result = DECODE_ABORT_LENGTH
            continue

        # Reduce false positives. All zero bytes will pass the CRC check.
        if bb[2] == 0x00 and bb[3] == 0x00 and bb[4] == 0x00 and bb[5] == 0x00 and bb[6] == 0x00:
            decoder.log(2, fn, "skipping all zeros")
            result = DECODE_ABORT_EARLY
            continue

        br = bytearray(7)
        for i in range(7):
            br[i] = reverse8(bb[i])
        decoder.log_bitrow(1, fn, br, 56, "reversed")

        # First 2 bytes appear to be sync/preamble
        tempf = s8(br[2])
        sensor_id = (br[3] << 8) | br[4]
        status = br[5]
        sensor_num = (status & 0x01) + 1

        # The two sensors use a different bit to denote low battery
        if sensor_num == 2:
            battery_low = 1 if (status & 0x04) else 0
        else:
            battery_low = 1 if (status & 0x02) else 0

        sensor_type = "F" if sensor_num == 2 else "R"
        channel_str = "2F" if sensor_num == 2 else "1R"

        crc = br[6]
        crcc = crc8le(br[2:], 4, 0x07, 0)
        decoder.logf(1, fn, "rawtemp=0x%02x id=%u sensor_num=%d batt=%s", tempf & 0xff, sensor_id, sensor_num,
                     "low" if battery_low else "ok")
        decoder.logf(2, fn, "crc=0x%02x crcc=0x%02x", crc, crcc)
        if crcc != crc:
            decoder.logf(2, fn, "bad CRC: %02x -", crcc)
            if crcc == (crc | 0x80):
                decoder.logf(2, fn, "CRC fix %02x - %02x", crc, crcc)
            else:
                result = DECODE_FAIL_MIC
                continue

        # Convert from sign-and-magnitude
        if tempf & 0x80:
            tempf = s8((tempf & 0x7f) * -1)

        # Validate temperature
        if -40 <= tempf <= 104:
            decoder.logf(1, fn, "valid temperature: %d", tempf)
        elif tempf == -127 or tempf == 127:
            decoder.logf(1, fn, "temperature %s operational range", "above" if tempf == 127 else "below")
        else:
            decoder.logf(1, fn, "skipping bad temperature: %d", tempf)
            result = DECODE_FAIL_SANITY
            continue

        decoder.logf(1, fn, "sensor 0x%04x - %d%c: %d F", sensor_id, sensor_num, sensor_type, tempf)
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Acurite-985",
            "id", "", DATA_INT, sensor_id,
            "channel", "", DATA_STRING, channel_str,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_F", "temperature", DATA_FORMAT, "%f F", DATA_DOUBLE, float(tempf),
            "status", "Status", DATA_INT, status,
            "mic", "Integrity", DATA_STRING, "CRC"))
        valid_cnt += 1

    if valid_cnt:
        return 1
    return result


@device(key="acurite_00275rm", name="Acurite 00275rm,00276rm Temp/Humidity with optional probe",
        modulation=OOK_PULSE_PWM, short_width=232, long_width=420, gap_limit=520, reset_limit=708, sync_width=632,
        fields=["model", "subtype", "id", "battery_ok", "temperature_C", "humidity", "water", "temperature_1_C",
                "humidity_1", "mic"])
def acurite_00275rm_decode(decoder, bitbuffer):
    """Acurite 00275rm Room Monitor sensors (the signal is repeated three times, combined as fallback)."""
    result = 0
    bitbuffer.invert()

    b_rows = []
    for row in range(bitbuffer.num_rows):
        if len(b_rows) < 3 and bitbuffer.bits_per_row[row] == 88:
            b_rows.append(bitbuffer.bb[row])

    # Combine signal if exactly three repeats were found
    if len(b_rows) == 3:
        bitbuffer.add_row()
        b = bitbuffer.bb[bitbuffer.num_rows - 1]
        for i in range(11):
            # The majority bit count wins
            b[i] = (b_rows[0][i] & b_rows[1][i]) | (b_rows[1][i] & b_rows[2][i]) | (b_rows[2][i] & b_rows[0][i])
        bitbuffer.bits_per_row[bitbuffer.num_rows - 1] = 88

    # Output the first valid row
    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] != 88:
            result = DECODE_ABORT_LENGTH
            continue
        b = bitbuffer.bb[row]

        if crc16lsb(b, 11, 0x00b2, 0x00d0) != 0:
            decoder.log_bitrow(1, "acurite_00275rm_decode", b, 11 * 8, "sensor bad CRC")
            result = DECODE_FAIL_MIC
            continue

        # Decode common fields
        id_ = (b[0] << 16) | (b[1] << 8) | b[3]
        battery_low = (b[2] & 0x40) == 0
        model_flag = b[2] & 1
        temp_raw = (b[4] << 4) | (b[5] >> 4)
        tempc = f32((temp_raw - 1000) * f32(0.1))
        probe = b[5] & 3
        humidity = ((b[6] & 0x1f) << 2) | (b[7] >> 6)

        # Water probe (detects water leak), valid only if (probe == 1)
        water = (b[7] & 0x0f) == 15
        # Soil probe (detects temperature), valid only if (probe == 2 || probe == 3)
        ptemp_raw = ((b[7] & 0x0f) << 8) | b[8]
        ptempc = f32((ptemp_raw - 1000) * f32(0.1))
        # Spot probe (detects temperature and humidity), valid only if (probe == 3)
        phumidity = b[9] & 0x7f

        decoder.output_data(data_make(
            "model", "", DATA_COND, model_flag, DATA_STRING, "Acurite-00275rm",
            "model", "", DATA_COND, not model_flag, DATA_STRING, "Acurite-00276rm",
            "subtype", "Probe", DATA_INT, probe,
            "id", "", DATA_INT, id_,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_C", "Celsius", DATA_FORMAT, "%.1f C", DATA_DOUBLE, tempc,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "water", "", DATA_COND, probe == 1, DATA_INT, int(water),
            "temperature_1_C", "Celsius", DATA_COND, probe == 2, DATA_FORMAT, "%.1f C", DATA_DOUBLE, ptempc,
            "temperature_1_C", "Celsius", DATA_COND, probe == 3, DATA_FORMAT, "%.1f C", DATA_DOUBLE, ptempc,
            "humidity_1", "Humidity", DATA_COND, probe == 3, DATA_FORMAT, "%u %%", DATA_INT, phumidity,
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1
    # Only returns the latest result, but better than nothing.
    return result
