"""Various Oregon Scientific protocols (v2.1 and v3, one Manchester-zerobit device).

Ported from rtl_433 src/devices/oregon_scientific.c (GPL-2.0-or-later),
Copyright (C) 2015 Helge Weissig, Denis Bodor, Tommy Vestermark, Karl Lattimer, deennoo, pclov3r, onlinux,
Pasquale Fiorillo.

Documentation: http://wmrx00.sourceforge.net/Arduino/OregonScientific-RF-Protocols.pdf
Note that at least for THN132N, THGR122N, THGR810 valid channel numbers are 1, 2, 4.
"""
from ..bit_util import crc8, f32, reflect_nibbles
from ..bitbuffer import BitBuffer
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device

# Sensors ID
ID_THGR122N = 0x1d20  # also THGR228N (#3121)
ID_THGR968 = 0x1d30
ID_BTHR918 = 0x5d50
ID_BHTR968 = 0x5d60
ID_RGR968 = 0x2d10
ID_THR228N = 0xec40
ID_THN132N = 0xec40  # same as THR228N but different packet size
ID_AWR129 = 0xec41  # similar to THR228N, but an extra 100s digit
ID_RTGN318 = 0x0cc3  # warning: id is from 0x0cc3 and 0xfcc3
ID_RTGN129 = 0x0cc3  # same as RTGN318 but different packet size
ID_THGR810 = 0xf024  # rolling ids 0xf024, 0xf224, 0xfa24 for rebranded sensor versions; original id is 0xf824
ID_THGR810a = 0xf8b4  # unconfirmed version
ID_THN802 = 0xc844
ID_PCR800 = 0x2914
ID_PCR800a = 0x2d14  # Different PCR800 ID - AU version I think
ID_WGR800 = 0x1984
ID_WGR800a = 0x1994  # unconfirmed version
ID_WGR968 = 0x3d00
ID_UV800 = 0xd874
ID_THN129 = 0xcc43  # THN129 Temp only
ID_RTHN129 = 0x0cd3  # RTHN129 Temp, clock sensors
ID_BTHGN129 = 0x5d53  # Baro, Temp, Hygro sensor
ID_UVR128 = 0xec70
ID_THGR328N = 0xcc23
ID_RTGR328N_1 = 0xdcc3
ID_RTGR328N_2 = 0xccc3
ID_RTGR328N_3 = 0xbcc3
ID_RTGR328N_4 = 0xacc3
ID_RTGR328N_5 = 0x9cc3
ID_RTGR328N_6 = 0x8ce3  # RF Time part
ID_RTGR328N_7 = 0x8ae3

EXPECTED_NUM_BYTES = 44  # ceil((335 + 11) / 8)

_F10 = f32(10.0)
_F100 = f32(100.0)
_F1000 = f32(1000.0)


def get_os_temperature(message):
    temp_c = f32(((message[5] >> 4) * 100 + (message[4] & 0x0f) * 10 + ((message[4] >> 4) & 0x0f)) / _F10)
    # The AWR129 BBQ thermometer has another digit to represent higher temperatures
    temp_c = f32(temp_c + (message[5] & 0x07) * _F100)
    # 0x08 is the sign bit
    if message[5] & 0x08:
        temp_c = -temp_c
    return temp_c


def get_os_rain_rate(message):
    # Nibbles 11..8 rain rate, LSD = 0.1 units per hour, 4321 = 123.4 units per hour
    return f32(((message[5] & 0x0f) * 1000 + (message[5] >> 4) * 100 + (message[4] & 0x0f) * 10
                + (message[4] >> 4)) / _F100)


def get_os_total_rain(message):
    # Nibbles 17..12 Total rain, LSD = 0.001, 654321 = 123.456
    t = f32((message[8] & 0x0f) * _F100)
    t = f32(t + f32(((message[8] >> 4) & 0x0f) * _F10))
    t = f32(t + (message[7] & 0x0f))
    t = f32(t + f32(((message[7] >> 4) & 0x0f) / _F10))
    t = f32(t + f32((message[6] & 0x0f) / _F100))
    t = f32(t + f32(((message[6] >> 4) & 0x0f) / _F1000))
    return t


def get_os_humidity(message):
    return ((message[6] & 0x0f) * 10) + (message[6] >> 4)


def get_os_uv(message):
    return ((message[4] & 0x0f) * 10) + (message[4] >> 4)


def cm180i_power(msg, offset):
    val = (msg[4 + offset * 2] << 8) | (msg[3 + offset * 2] & 0xF0)
    # tested across situations varying from 700 watt to more than 8000 watt (exactly equals to 1+1/160)
    return int(f32(f32(val) * f32(1.00625))) & 0xFFFFFFFF


def cm180i_total(msg):
    val = 0
    if (msg[1] & 0x0F) == 0:
        # Sensor returns total only if nibble#4 == 0
        val = (msg[14] << 40) | (msg[13] << 32) | (msg[12] << 24) | (msg[11] << 16) | (msg[10] << 8) | msg[9]
    return val


def swap_nibbles(byte):
    return ((byte & 0xf) << 4) | (byte >> 4)


def cm180_power(msg):
    val = (msg[4] << 8) | (msg[3] & 0xF0)
    return int(f32(f32(val) * f32(1.00625))) & 0xFFFFFFFF


def cm180_total(msg):
    val = 0
    if (msg[1] & 0x0F) == 0:
        val = msg[10] << 40
        val += msg[9] << 32
        val += msg[8] << 24
        val += msg[7] << 16
        val += msg[6] << 8
        val += msg[5]
    return val


def validate_os_checksum(decoder, msg, checksum_nibble_idx):
    """Oregon Scientific v2.1 and v3 checksum is a 1 byte 'sum of nibbles' checksum with the 2 nibbles of the
    checksum byte swapped. Returns 0 if valid, 1 on error."""
    sum_of_nibbles = 0
    for i in range(0, checksum_nibble_idx - 1, 2):
        val = msg[i >> 1]
        sum_of_nibbles += (val >> 4) + (val & 0x0f)
    if checksum_nibble_idx & 1:
        sum_of_nibbles += msg[checksum_nibble_idx >> 1] >> 4
        checksum = (msg[checksum_nibble_idx >> 1] & 0x0f) | (msg[(checksum_nibble_idx + 1) >> 1] & 0xf0)
    else:
        checksum = (msg[checksum_nibble_idx >> 1] >> 4) | ((msg[checksum_nibble_idx >> 1] & 0x0f) << 4)
    sum_of_nibbles &= 0xff
    if sum_of_nibbles == checksum:
        return 0
    decoder.logf(1, "validate_os_checksum", "Checksum error, expected: %02x calculated: %02x", checksum,
                 sum_of_nibbles)
    decoder.log_bitrow(1, "validate_os_checksum", msg, ((checksum_nibble_idx + 4) >> 1) * 8, "Message")
    return 1


def validate_os_v2_message(decoder, msg, bits_expected, msg_bits, nibbles_in_checksum):
    # Compare number of valid bits processed vs number expected
    if bits_expected == msg_bits:
        return validate_os_checksum(decoder, msg, nibbles_in_checksum)
    decoder.log_bitrow(1, "validate_os_v2_message", msg, msg_bits,
                       "Bit validation error, expected %d bits, Message" % bits_expected)
    return 1


def _out(decoder, *args):
    decoder.output_data(data_make(*args))
    return 1


def oregon_scientific_v2_1_decode(decoder, bitbuffer):
    b = bitbuffer.bb[0]

    # Check 2nd and 3rd bytes of stream for possible Oregon Scientific v2.1 sensor data
    # (skip first byte to get past sync/startup bit errors)
    if (b[1] != 0x55 or b[2] != 0x55) and (b[1] != 0xAA or b[2] != 0xAA):
        if b[3] != 0:
            decoder.log_bitrow(1, "oregon_scientific_v2_1_decode", b, bitbuffer.bits_per_row[0],
                               "Badly formatted OS v2.1 message")
        return DECODE_ABORT_EARLY

    databits = BitBuffer()
    msg = databits.bb[0]

    # Possible v2.1 Protocol message
    sync_test_val = (b[3] << 24) | (b[4] << 16) | (b[5] << 8) | b[6]

    # Could be extra/dropped bits in stream. Look for sync byte at expected position +/- some bits in either direction
    for pattern_index in range(8):
        mask = (0xffff0000 >> pattern_index) & 0xFFFFFFFF
        pattern = (0x55990000 >> pattern_index) & 0xFFFFFFFF
        pattern2 = (0xaa990000 >> pattern_index) & 0xFFFFFFFF
        decoder.logf(1, "oregon_scientific_v2_1_decode", "OS v2.1 sync search, test=%08x p=%08x m=%08x",
                     sync_test_val, pattern, mask)
        if (sync_test_val & mask) != pattern and (sync_test_val & mask) != pattern2:
            continue  # DECODE_ABORT_EARLY
        # Found sync byte - start working on decoding the stream data.
        decoder.logf(1, "oregon_scientific_v2_1_decode", "OS v2.1 sync %08x found, decode at bit %d", sync_test_val,
                     pattern_index)
        bitbuffer.manchester_decode(0, pattern_index + 40, databits, 173)
        reflect_nibbles(databits.bb[0], (databits.bits_per_row[0] + 7) // 8)
        break

    msg_bits = databits.bits_per_row[0]
    sensor_id = (msg[0] << 8) | msg[1]
    channel = (msg[2] >> 4) & 0x0f
    device_id = (msg[2] & 0x0f) | (msg[3] & 0xf0)
    battery_low = (msg[3] >> 2) & 0x01
    ok = int(not battery_low)
    fn = "oregon_scientific_v2_1_decode"
    decoder.logf(1, fn, "Found sensor type (%04x)", sensor_id)

    if sensor_id == ID_THGR122N or sensor_id == ID_THGR968:
        if (validate_os_v2_message(decoder, msg, 68, msg_bits, 15) != 0
                and validate_os_v2_message(decoder, msg, 76, msg_bits, 15) != 0):
            return 0
        is_thgr228n = sensor_id == ID_THGR122N and msg_bits == 68
        is_thgr122n = sensor_id == ID_THGR122N and msg_bits == 76  # the last byte is unused and not in the checksum
        is_thgr968 = sensor_id == ID_THGR968
        return _out(
            decoder,
            "model", "", DATA_COND, is_thgr968, DATA_STRING, "Oregon-THGR968",
            "model", "", DATA_COND, is_thgr122n, DATA_STRING, "Oregon-THGR122N",
            "model", "", DATA_COND, is_thgr228n, DATA_STRING, "Oregon-THGR228N",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, get_os_temperature(msg),
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, get_os_humidity(msg),
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_WGR968:
        if validate_os_v2_message(decoder, msg, 94, msg_bits, 17) != 0:
            return 0
        quadrant = f32((msg[4] & 0x0f) * 10 + ((msg[4] >> 4) & 0x0f) * 1 + ((msg[5] >> 4) & 0x0f) * 100)
        avg = f32(f32(f32(((msg[7] >> 4) & 0x0f) / _F10) + (msg[7] & 0x0f) * f32(1.0))
                  + f32(((msg[8] >> 4) & 0x0f) / _F10))
        gust = f32(f32(f32((msg[5] & 0x0f) / _F10) + ((msg[6] >> 4) & 0x0f) * f32(1.0))
                   + f32((msg[6] & 0x0f) / _F10))
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-WGR968",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "wind_max_m_s", "Gust", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, gust,
            "wind_avg_m_s", "Average", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, avg,
            "wind_dir_deg", "Direction", DATA_FORMAT, "%.1f degrees", DATA_DOUBLE, quadrant,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_BHTR968:
        if validate_os_v2_message(decoder, msg, 92, msg_bits, 19) != 0:
            return 0
        temp_c = get_os_temperature(msg)
        pressure = f32(((msg[7] & 0x0f) | (msg[8] & 0xf0)) + 856)
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-BHTR968",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "temperature_C", "Celsius", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, get_os_humidity(msg),
            "pressure_hPa", "Pressure", DATA_FORMAT, "%.0f hPa", DATA_DOUBLE, pressure,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_BTHR918:
        # Similar to the BHTR968, but smaller message and slightly different pressure offset
        if validate_os_v2_message(decoder, msg, 84, msg_bits, 19) != 0:
            return 0
        temp_c = get_os_temperature(msg)
        pressure = f32(((msg[7] & 0x0f) | (msg[8] & 0xf0)) + 795)
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-BTHR918",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "temperature_C", "Celsius", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, get_os_humidity(msg),
            "pressure_hPa", "Pressure", DATA_FORMAT, "%.0f hPa", DATA_DOUBLE, pressure,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_RGR968:
        if validate_os_v2_message(decoder, msg, 80, msg_bits, 16) != 0:
            return 0
        rain_rate = f32(((msg[4] & 0x0f) * 100 + (msg[4] >> 4) * 10 + ((msg[5] >> 4) & 0x0f)) / _F10)
        total_rain = f32(((msg[7] & 0xf) * 10000 + (msg[7] >> 4) * 1000 + (msg[6] & 0xf) * 100
                          + (msg[6] >> 4) * 10 + (msg[5] & 0xf)) / _F10)
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-RGR968",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "rain_rate_mm_h", "Rain Rate", DATA_FORMAT, "%.2f mm/h", DATA_DOUBLE, rain_rate,
            "rain_mm", "Total Rain", DATA_FORMAT, "%.2f mm", DATA_DOUBLE, total_rain,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif (sensor_id == ID_THR228N or sensor_id == ID_AWR129) and msg_bits == 76:
        if validate_os_v2_message(decoder, msg, 76, msg_bits, 12) != 0:
            return 0
        temp_c = get_os_temperature(msg)
        return _out(
            decoder,
            "model", "", DATA_COND, sensor_id == ID_THR228N, DATA_STRING, "Oregon-THR228N",
            "model", "", DATA_COND, sensor_id == ID_AWR129, DATA_STRING, "Oregon-AWR129",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "temperature_C", "Celsius", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_THN132N and msg_bits == 64:
        if validate_os_v2_message(decoder, msg, 64, msg_bits, 12) != 0:
            return 0
        # Sanity check BCD digits
        if ((msg[5] >> 4) & 0x0F) > 9 or (msg[4] & 0x0F) > 9 or ((msg[4] >> 4) & 0x0F) > 9:
            decoder.log(1, fn, "THN132N Message failed BCD sanity check.")
            return DECODE_FAIL_SANITY
        temp_c = get_os_temperature(msg)
        # Sanity check value
        if temp_c > 70 or temp_c < -50:
            decoder.logf(1, fn, "THN132N failed value sanity check: temp %.1fC.", temp_c)
            return DECODE_FAIL_SANITY
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-THN132N",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "temperature_C", "Celsius", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif (sensor_id & 0x0fff) == ID_RTGN129 and msg_bits == 80:
        if validate_os_v2_message(decoder, msg, 80, msg_bits, 15) != 0:
            return 0
        temp_c = get_os_temperature(msg)
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-RTGN129",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,  # 1 to 5
            "battery_ok", "Battery", DATA_INT, ok,
            "temperature_C", "Celsius", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, get_os_humidity(msg),
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif (sensor_id in (ID_RTGR328N_1, ID_RTGR328N_2, ID_RTGR328N_3, ID_RTGR328N_4, ID_RTGR328N_5)
          and msg_bits == 173):
        if validate_os_v2_message(decoder, msg, 173, msg_bits, 15) != 0:
            return 0
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-RTGR328N",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,  # 1 to 5
            "battery_ok", "Battery", DATA_INT, ok,
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, get_os_temperature(msg),
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, get_os_humidity(msg),
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_RTGR328N_6 or sensor_id == ID_RTGR328N_7:
        if validate_os_v2_message(decoder, msg, 100, msg_bits, 21) != 0:
            return 0
        year = (msg[9] & 0x0F) * 10 + ((msg[9] & 0xF0) >> 4) + 2000
        month = (msg[8] & 0xF0) >> 4
        day = (msg[7] & 0x0F) * 10 + ((msg[7] & 0xF0) >> 4)
        hours = (msg[6] & 0x0F) * 10 + ((msg[6] & 0xF0) >> 4)
        minutes = (msg[5] & 0x0F) * 10 + ((msg[5] & 0xF0) >> 4)
        seconds = (msg[4] & 0x0F) * 10 + ((msg[4] & 0xF0) >> 4)
        clock_str = "%04d-%02d-%02dT%02d:%02d:%02d" % (year, month, day, hours, minutes, seconds)
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-RTGR328N",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,  # 1 to 5
            "battery_ok", "Battery", DATA_INT, ok,
            "radio_clock", "Radio Clock", DATA_STRING, clock_str,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif (sensor_id & 0x0fff) == ID_RTGN318:
        if msg_bits == 76 and validate_os_v2_message(decoder, msg, 76, msg_bits, 15) == 0:
            temp_c = get_os_temperature(msg)
            return _out(
                decoder,
                "model", "", DATA_STRING, "Oregon-RTGN318",
                "id", "House Code", DATA_INT, device_id,
                "channel", "Channel", DATA_INT, channel,  # 1 to 5
                "battery_ok", "Battery", DATA_INT, ok,
                "temperature_C", "Celsius", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
                "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, get_os_humidity(msg),
                "mic", "Integrity", DATA_STRING, "CHECKSUM")
        elif msg_bits == 100 and validate_os_v2_message(decoder, msg, 100, msg_bits, 21) == 0:
            return 0  # RF Clock message ??

    elif sensor_id == ID_THN129 or (sensor_id & 0x0FFF) == ID_RTHN129:
        if validate_os_v2_message(decoder, msg, 68, msg_bits, 12) == 0:
            temp_c = get_os_temperature(msg)
            return _out(
                decoder,
                "model", "", DATA_COND, sensor_id == ID_THN129, DATA_STRING, "Oregon-THN129",
                "model", "", DATA_COND, sensor_id != ID_THN129, DATA_STRING, "Oregon-RTHN129",
                "id", "House Code", DATA_INT, device_id,
                "channel", "Channel", DATA_INT, channel,  # 1 to 5
                "battery_ok", "Battery", DATA_INT, ok,
                "temperature_C", "Celsius", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
                "mic", "Integrity", DATA_STRING, "CHECKSUM")
        elif msg_bits == 104 and validate_os_v2_message(decoder, msg, 104, msg_bits, 18) == 0:
            return 0  # RF Clock message

    elif sensor_id == ID_BTHGN129:
        if validate_os_v2_message(decoder, msg, 92, msg_bits, 19) != 0:
            return 0
        temp_c = get_os_temperature(msg)
        # Pressure is given in hPa. You may need to adjust the offset according to your altitude level
        pressure = f32(((msg[7] & 0x0f) | (msg[8] & 0xf0)) * 2 + (msg[8] & 0x01) + 600)
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-BTHGN129",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,  # 1 to 5
            "battery_ok", "Battery", DATA_INT, ok,
            "temperature_C", "Celsius", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, get_os_humidity(msg),
            "pressure_hPa", "Pressure", DATA_FORMAT, "%.2f hPa", DATA_DOUBLE, pressure,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_UVR128 and msg_bits == 148:
        if validate_os_v2_message(decoder, msg, 148, msg_bits, 12) != 0:
            return 0
        # Sanity check BCD digits
        if ((msg[4] >> 4) & 0x0F) > 9 or (msg[4] & 0x0F) > 9:
            decoder.log(1, fn, "UVR128 Message failed BCD sanity check.")
            return DECODE_FAIL_SANITY
        uvidx = get_os_uv(msg)
        # Sanity check value
        if uvidx < 0 or uvidx > 25:
            decoder.logf(1, fn, "UVR128 failed values sanity check: uv %u.", uvidx)
            return DECODE_FAIL_SANITY
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-UVR128",
            "id", "House Code", DATA_INT, device_id,
            "uvi", "UV Index", DATA_FORMAT, "%.0f", DATA_DOUBLE, float(uvidx),
            "battery_ok", "Battery", DATA_INT, ok,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_THGR328N:
        if validate_os_v2_message(decoder, msg, 173, msg_bits, 15) != 0:
            return 0
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-THGR328N",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,  # 1 to 5
            "battery_ok", "Battery", DATA_INT, ok,
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, get_os_temperature(msg),
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, get_os_humidity(msg),
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif msg_bits > 16:
        decoder.log_bitrow(1, fn, msg, msg_bits, "Unrecognized OS v2.1 message (type %04x)" % sensor_id)
    else:
        decoder.log_bitrow(1, fn, b, bitbuffer.bits_per_row[0],
                           "Possible OS v2.1 message, but sync nibble not found. Raw")
    return 0


def oregon_scientific_v3_decode(decoder, bitbuffer):
    b = bitbuffer.bb[0]
    fn = "oregon_scientific_v3_decode"

    # Check stream for possible Oregon Scientific v3 protocol preamble
    if (((b[0] & 0xf) != 0x0f or b[1] != 0xff or (b[2] & 0xc0) != 0xc0)
            and ((b[0] & 0xf) != 0x00 or b[1] != 0x00 or (b[2] & 0xc0) != 0x00)):
        if b[3] != 0:
            decoder.log_bitrow(1, fn, b, bitbuffer.bits_per_row[0], "Unrecognized Msg in OS v3")
        return DECODE_ABORT_EARLY

    msg = bytearray(EXPECTED_NUM_BYTES)
    msg_pos = 0
    msg_len = 0

    # full preamble is 00 00 00 5 (shorter for WGR800X)
    os_pattern = bytes([0x00, 0x05])
    # CM180 preamble is 00 00 00 46, with 0x46 already data
    cm180_pattern = bytes([0x00, 0x46])
    cm180i_pattern = bytes([0x00, 0x4A])
    # CM130 preamble is 00 00 00 60, with 0x60 already data
    cm130_pattern = bytes([0x00, 0x00, 0x00, 0x60])
    # workaround for a broken manchester demod: CM160 preamble might look like 7f ff ff aa, i.e. ff ff f5
    alt_pattern = bytes([0xff, 0xf5])

    n0 = bitbuffer.bits_per_row[0]
    os_pos = bitbuffer.search(0, 0, os_pattern, 16) + 16
    cm180_pos = bitbuffer.search(0, 0, cm180_pattern, 16) + 8  # keep the 0x46
    cm180i_pos = bitbuffer.search(0, 0, cm180i_pattern, 16) + 8  # keep the 0x46
    cm130_pos = bitbuffer.search(0, 0, cm130_pattern, len(cm130_pattern) * 8) + 24  # keep the 0x60
    alt_pos = bitbuffer.search(0, 0, alt_pattern, 16) + 16

    if n0 - os_pos >= 7 * 8:
        msg_pos = os_pos
        msg_len = n0 - os_pos
    # 52 bits: secondary frame (instant watts only); 108 bits: primary frame (instant watts + cumulative wattshour)
    elif n0 - cm180_pos >= 52:
        msg_pos = cm180_pos
        msg_len = n0 - cm180_pos
    elif n0 - cm180i_pos >= 84:
        msg_pos = cm180i_pos
        msg_len = n0 - cm180i_pos
    elif n0 - cm130_pos >= 96:
        msg_pos = cm130_pos
        msg_len = n0 - cm130_pos
    elif n0 - alt_pos >= 7 * 8:
        msg_pos = alt_pos
        msg_len = n0 - alt_pos

    if msg_len == 0 or msg_len > len(msg) * 8:
        return DECODE_ABORT_EARLY

    bitbuffer.extract_bytes(0, msg_pos, msg, msg_len)
    reflect_nibbles(msg, (msg_len + 7) // 8)

    sensor_id = (msg[0] << 8) | msg[1]  # not for CM sensor types
    channel = (msg[2] >> 4) & 0x0f
    device_id = (msg[2] & 0x0f) | (msg[3] & 0xf0)
    battery_low = (msg[3] >> 2) & 0x01
    ok = int(not battery_low)

    if (sensor_id & 0xf0ff) == ID_THGR810 or sensor_id == ID_THGR810a:
        # rolling ids 0xf024, 0xf224, 0xf824, 0xfa24, 3 from 4 nibbles are checked see #3221
        if validate_os_checksum(decoder, msg, 15) != 0:
            return DECODE_FAIL_MIC
        # Sanity check BCD digits
        if (((msg[5] >> 4) & 0x0F) > 9 or (msg[4] & 0x0F) > 9 or ((msg[4] >> 4) & 0x0F) > 9
                or (msg[6] & 0x0F) > 9 or ((msg[6] >> 4) & 0x0F) > 9):
            decoder.log(1, fn, "THGR810 Message failed BCD sanity check.")
            return DECODE_FAIL_SANITY
        temp_c = get_os_temperature(msg)
        humidity = get_os_humidity(msg)
        # Sanity check values
        if temp_c > 70 or temp_c < -50:
            decoder.logf(1, fn, "THGR810 failed value sanity check: temp %.1fC hum %d%%.", temp_c, humidity)
            return DECODE_FAIL_SANITY
        tx_button = msg[0] & 1  # unused sensor id bits
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-THGR810",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "button", "Button", DATA_COND, tx_button, DATA_INT, tx_button,
            "battery_ok", "Battery", DATA_INT, ok,
            "temperature_C", "Celsius", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_THN802:
        if validate_os_checksum(decoder, msg, 12) != 0:
            return DECODE_FAIL_MIC
        temp_c = get_os_temperature(msg)
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-THN802",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "temperature_C", "Celsius", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_UV800:
        if validate_os_checksum(decoder, msg, 13) != 0:
            return DECODE_FAIL_MIC
        uvidx = get_os_uv(msg)
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-UV800",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "uvi", "UV Index", DATA_FORMAT, "%.0f", DATA_DOUBLE, float(uvidx),
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_PCR800:
        if validate_os_checksum(decoder, msg, 18) != 0:
            return DECODE_FAIL_MIC
        # Sanity check BCD digits
        if any((msg[i] & 0x0F) > 9 or ((msg[i] >> 4) & 0x0F) > 9 for i in range(4, 9)):
            decoder.log(1, fn, "PCR800 Message failed BCD sanity check.")
            return DECODE_FAIL_SANITY
        rain_rate = get_os_rain_rate(msg)
        total_rain = get_os_total_rain(msg)
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-PCR800",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "rain_rate_in_h", "Rain Rate", DATA_FORMAT, "%5.1f in/h", DATA_DOUBLE, rain_rate,
            "rain_in", "Total Rain", DATA_FORMAT, "%7.3f in", DATA_DOUBLE, total_rain,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_PCR800a:
        if validate_os_checksum(decoder, msg, 18) != 0:
            return DECODE_FAIL_MIC
        rain_rate = get_os_rain_rate(msg)
        total_rain = get_os_total_rain(msg)
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-PCR800a",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "rain_rate_in_h", "Rain Rate", DATA_FORMAT, "%.1f in/h", DATA_DOUBLE, rain_rate,
            "rain_in", "Total Rain", DATA_FORMAT, "%.1f in", DATA_DOUBLE, total_rain,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif sensor_id == ID_WGR800 or sensor_id == ID_WGR800a:
        if validate_os_checksum(decoder, msg, 17) != 0:
            return DECODE_FAIL_MIC
        # Sanity check BCD digits
        if ((msg[5] & 0x0F) > 9 or ((msg[6] >> 4) & 0x0F) > 9 or (msg[6] & 0x0F) > 9
                or ((msg[7] >> 4) & 0x0F) > 9 or (msg[7] & 0x0F) > 9 or ((msg[8] >> 4) & 0x0F) > 9):
            decoder.log(1, fn, "WGR800 failed BCD sanity check.")
            return DECODE_FAIL_SANITY
        f1 = f32(1.0)
        gust = f32(f32(f32((msg[5] & 0x0f) / f32(10.0)) + ((msg[6] >> 4) & 0x0f) * f1) + (msg[6] & 0x0f) * f32(10.0))
        avg = f32(f32(f32(((msg[7] >> 4) & 0x0f) / f32(10.0)) + (msg[7] & 0x0f) * f1)
                  + ((msg[8] >> 4) & 0x0f) * f32(10.0))
        quadrant = f32(((msg[4] >> 4) & 0x0f) * f32(22.5))
        # Sanity check values
        if gust < 0 or gust > 56 or avg < 0 or avg > 56:
            decoder.logf(1, fn, "WGR800 failed value sanity check: wind_max_m_s %.1f wind_avg_m_s %.1f.", gust, avg)
            return DECODE_FAIL_SANITY
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-WGR800",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, ok,
            "wind_max_m_s", "Gust", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, gust,
            "wind_avg_m_s", "Average", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, avg,
            "wind_dir_deg", "Direction", DATA_FORMAT, "%.1f degrees", DATA_DOUBLE, quadrant,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif msg[0] in (0x20, 0x21, 0x22, 0x23, 0x24):  # Owl CM160 Readings
        msg[0] = msg[0] & 0x0F
        if validate_os_checksum(decoder, msg, 22) != 0:
            return DECODE_FAIL_MIC
        id_ = msg[1] & 0x0F
        current_amps = swap_nibbles(msg[3]) | ((msg[4] >> 4) << 8)
        current_watts = current_amps * 0.07 * 230  # Assuming device is running in 230V country
        total_amps = float((swap_nibbles(msg[10]) << 36) | (swap_nibbles(msg[9]) << 28)
                           | (swap_nibbles(msg[8]) << 20) | (swap_nibbles(msg[7]) << 12)
                           | (swap_nibbles(msg[6]) << 4) | (msg[5] & 0xf))
        total_kwh = total_amps * 230.0 / 3600.0 / 1000.0 * 1.12  # result compares to the CM160 LCD display
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-CM160",
            "id", "House Code", DATA_INT, id_,
            "power_W", "Power", DATA_FORMAT, "%7.4f W", DATA_DOUBLE, current_watts,
            "energy_kWh", "Energy", DATA_FORMAT, "%7.4f kWh", DATA_DOUBLE, total_kwh,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif msg[0] == 0x26:  # Owl CM180 readings
        msg[0] = msg[0] & 0x0f
        if validate_os_checksum(decoder, msg, 23) != 0:
            return DECODE_FAIL_MIC
        for k in range(EXPECTED_NUM_BYTES):  # Reverse nibbles
            msg[k] = ((msg[k] & 0xF0) >> 4) | ((msg[k] & 0x0F) << 4)
        sequence = msg[1] & 0x0F
        id_ = msg[2] << 8 | (msg[1] & 0xF0)
        batt_low = msg[3] & 0x1  # 8th bit instead of 6th commonly used for other devices
        ipower = cm180_power(msg)
        itotal = cm180_total(msg)
        total_energy = f32(f32(f32(itotal) / f32(3600.0)) / f32(1000.0))
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-CM180",
            "id", "House Code", DATA_INT, id_,
            "battery_ok", "Battery", DATA_INT, int(not batt_low),
            "power_W", "Power", DATA_FORMAT, "%d W", DATA_INT, ipower,
            "energy_kWh", "Energy", DATA_COND, itotal != 0, DATA_FORMAT, "%.2f kWh", DATA_DOUBLE, total_energy,
            "sequence", "sequence number", DATA_INT, sequence,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    elif msg[0] == 0x25:  # Owl CM180i readings
        msg[0] = msg[0] & 0x0f
        # checksum not validated in the original either
        for k in range(EXPECTED_NUM_BYTES):  # Reverse nibbles
            msg[k] = ((msg[k] & 0xF0) >> 4) | ((msg[k] & 0x0F) << 4)
        sequence = msg[1] & 0x0F
        id_ = msg[2] << 8 | (msg[1] & 0xF0)
        batt_low = 1 if (msg[3] & 0x40) else 0
        ipower1 = cm180i_power(msg, 0)
        ipower2 = cm180i_power(msg, 1)
        ipower3 = cm180i_power(msg, 2)
        itotal = 0
        if msg_len >= 140:
            itotal = cm180i_total(msg)
        # Convert `itotal` which is in Ws (or J) to kWh unit.
        total_energy = f32(f32(f32(itotal) / f32(3600.0)) / f32(1000.0))
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-CM180i",
            "id", "House Code", DATA_INT, id_,
            "battery_ok", "Battery", DATA_INT, int(not batt_low),
            "power1_W", "Power1", DATA_FORMAT, "%d W", DATA_INT, ipower1,
            "power2_W", "Power2", DATA_FORMAT, "%d W", DATA_INT, ipower2,
            "power3_W", "Power3", DATA_FORMAT, "%d W", DATA_INT, ipower3,
            "energy_kWh", "Energy", DATA_COND, itotal != 0, DATA_FORMAT, "%.2f kWh", DATA_DOUBLE, total_energy,
            "sequence", "sequence number", DATA_INT, sequence)

    elif msg[0] == 0x60:  # Owl CM130 readings
        # 12-byte message (after reflect_nibbles): 60 II II PP 00 P. EE EE EE EE XX
        # checksum: CRC-8 (poly 0x07) over bytes 1..10, swapped-nibble in byte 11
        if crc8(msg[1:], 10, 0x07, 0x00) != swap_nibbles(msg[11]):
            decoder.log_bitrow(1, fn, msg, 96, "CM130 checksum fail")
            return DECODE_FAIL_MIC
        for k in range(12):  # Reverse nibbles
            msg[k] = swap_nibbles(msg[k])
        id_ = msg[2]
        power_w = ((msg[4] << 8) | msg[3]) * 16  # 16-bit LE count, 16 W per count
        # 32-bit LE cumulative energy counter. Scale is 1/8192 kWh per count (fit against the console, see #1493).
        energy_cnt = msg[6] | (msg[7] << 8) | (msg[8] << 16) | (msg[9] << 24)
        energy_kwh = f32(f32(energy_cnt) / f32(8192.0))
        return _out(
            decoder,
            "model", "", DATA_STRING, "Oregon-CM130",
            "id", "House Code", DATA_INT, id_,
            "power_W", "Power", DATA_FORMAT, "%d W", DATA_INT, power_w,
            "energy_kWh", "Energy", DATA_FORMAT, "%.2f kWh", DATA_DOUBLE, energy_kwh,
            "mic", "Integrity", DATA_STRING, "CRC")

    elif msg[0] != 0 and msg[1] != 0:  # sync nibble was found and some data is present...
        decoder.log(1, fn, "Message received from unrecognized Oregon Scientific v3 sensor.")
        decoder.log_bitrow(1, fn, msg, msg_len, "Message")
        decoder.log_bitrow(1, fn, b, bitbuffer.bits_per_row[0], "Raw")
    elif b[3] != 0:
        decoder.log(1, fn, "Possible OS v3 message, but sync nibble not found")
        decoder.log_bitrow(1, fn, b, bitbuffer.bits_per_row[0], "Raw Data")

    return DECODE_FAIL_SANITY


@device(key="oregon_scientific", name="Oregon Scientific Weather Sensor", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=440, long_width=0, reset_limit=2400,
        fields=["model", "id", "channel", "button", "battery_ok", "temperature_C", "humidity", "rain_rate_mm_h",
                "rain_rate_in_h", "rain_mm", "rain_in", "wind_max_m_s", "wind_avg_m_s", "wind_dir_deg",
                "pressure_hPa", "uvi", "power_W", "energy_kWh", "radio_clock", "sequence", "mic"])
def oregon_scientific_decode(decoder, bitbuffer):
    ret = oregon_scientific_v2_1_decode(decoder, bitbuffer)
    if ret <= 0:
        ret = oregon_scientific_v3_decode(decoder, bitbuffer)
    return ret
