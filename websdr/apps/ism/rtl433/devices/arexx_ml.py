"""Arexx Multilogger (IP-HA90, IP-TH78EXT, TSN-70E).

Ported from rtl_433 src/devices/arexx_ml.c (GPL-2.0-or-later), Copyright (C) 2023 Christian W. Zuckschwerdt
<zany@triq.net>. Protocol analysis by MacH-21, TSN-70E by inonoob.

FSK modulated with Manchester encoding, half-bit width is 208 us (2400bps MC). Polarity is inverted and the
preamble+sync is aaaaaaaa55. CRC8 with poly 0x31 and init 0xc0. Message layout ``LL IIII SSSS UUUU XX YY`` (length, id
little-endian where an even number means temperature, raw sensor value, optional extra data, CRC, inverted CRC).
"""
from ..bit_util import f32, s16
from ..bit_util import crc8le
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


def _sht10_humidity(sens_val):
    return f32(-2.0468 + 0.0367 * sens_val - 1.5955E-6 * sens_val * sens_val)


@device(key="arexx_ml", name="Arexx Multilogger IP-HA90, IP-TH78EXT, TSN-70E", modulation=FSK_PULSE_MANCHESTER_ZEROBIT,
        short_width=208, long_width=208, reset_limit=450,
        fields=["model", "id", "temperature_C", "temperature_alert", "humidity", "sensor_raw", "mic"])
def arexx_ml_decode(decoder, bitbuffer):
    fn = "arexx_ml_decode"
    preamble = bytes([0xaa, 0xaa, 0x55])  # 24 bits

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY  # we expect a single row
    if bitbuffer.bits_per_row[0] < 64 or bitbuffer.bits_per_row[0] > 140:
        return DECODE_ABORT_EARLY  # we expect around 88 to 138 bits

    bitbuffer.invert()

    msg_len = -1
    b = bytearray(9)  # allow up to 9 byte messages
    for i in range(bitbuffer.num_rows):
        pos = bitbuffer.search(i, 0, preamble, 24)
        pos += 24
        if pos + 64 > bitbuffer.bits_per_row[i]:
            continue  # too short or not found
        bitbuffer.extract_bytes(i, pos, b, len(b) * 8)
        msg_len = b[0]
        break

    if msg_len <= 0:
        decoder.log(2, fn, "Couldn't find preamble")
        return DECODE_FAIL_SANITY
    if msg_len > len(b) - 2:  # Check max data length excluding checksums
        decoder.log(2, fn, "Invalid msg length field")
        return DECODE_FAIL_SANITY

    chk = crc8le(b, msg_len, 0x31, 0x00)
    if chk != b[msg_len]:
        decoder.log(2, fn, "CRC fail")
        return DECODE_FAIL_MIC

    # Extract data from buffer
    id_ = (b[2] << 8) | b[1]  # little-endian
    sens_val = (b[3] << 8) | b[4]  # big-endian?

    # Decode readings
    temp_c = 0.0
    humidity = 0.0
    is_humi = 0
    is_temp = 0
    is_alert = 0
    temp_alert = 0

    if msg_len == 5 and (id_ & 0xF000) == 0x2000:
        # temperature reading from TL-3TSN, TSN-33MN, etc.
        is_temp = 1
        temp_c = f32(s16(sens_val) * f32(0.0078125))
    elif msg_len == 5 and (id_ & 0xF001) == 0x4000:
        # temperature reading from TSN-TH70E, IP-TH70EXT, etc. (SHT10 Temperature)
        is_temp = 1
        temp_c = f32(f32(sens_val * f32(0.01)) - f32(40.0))  # offset actually varies by Vdd
    elif msg_len == 5 and (id_ & 0xF001) == 0x4001:
        # humidity reading from TSN-TH70E, IP-TH70EXT, etc. (SHT10 Humidity)
        is_humi = 1
        sens_val = s16(sens_val)
        humidity = _sht10_humidity(sens_val)
    elif msg_len == 6:
        is_temp = is_alert = 1
        # MCP9808 Ambient Temperature Register "5-4":
        temp_alert = (sens_val >> 13) & 7
        temp_raw = s16(sens_val << 3)  # uses sign-extend
        temp_c = float(int(temp_raw / 128))
    elif msg_len == 7:
        # TSN-70E variant with an extended, 24-bit ID, s.a. #3488
        id_ = (b[3] << 16) | (b[2] << 8) | b[1]  # little-endian
        sens_val = (b[5] << 8) | b[6]  # b[4] is unused/unknown
        if id_ & 1:
            is_humi = 1
            sens_val = s16(sens_val)
            humidity = _sht10_humidity(sens_val)
        else:
            is_temp = 1
            temp_c = f32(f32(sens_val * f32(0.01)) - f32(40.0))  # offset actually varies by Vdd

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Arexx-ML",
        "id", "ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "temperature_C", "Temperature", DATA_COND, is_temp, DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
        "temperature_alert", "Alert", DATA_COND, is_alert, DATA_FORMAT, "%x", DATA_INT, temp_alert,
        "humidity", "Humidity", DATA_COND, is_humi, DATA_FORMAT, "%.1f %%", DATA_DOUBLE, humidity,
        "sensor_raw", "Sensor Raw", DATA_FORMAT, "%04x", DATA_INT, sens_val,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
