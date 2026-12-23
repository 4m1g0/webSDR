"""Schou 72543 Day Rain Gauge.

Ported from rtl_433 src/devices/schou_72543_rain.c (GPL-2.0-or-later), contributed and discovered by Jesper M. Nielsen,
based upon ambient_weather.c.

Also Motonet MTX rain gauge, MarQuant Wireless Rain Gauge, TFA Dostmann 30.3252.01/47.3006.01, ADE WS1907. Code
example: {65}a1f88cf6ff3506550: 16 bit id, status bits, running count, 16 bit rain (1/10 mm), 16 bit temperature, 8 bit sum.
"""
from ..bit_util import add_bytes, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="schou_72543_rain",
        name="Schou 72543 Day Rain Gauge, Motonet MTX Rain, MarQuant Rain Gauge, TFA Dostmann 30.3252.01/47.3006.01 "
             "Rain Gauge and Thermometer, ADE WS1907",
        modulation=OOK_PULSE_PWM, short_width=972, long_width=2680, sync_width=7328, reset_limit=2712,
        fields=["model", "id", "temperature_F", "rain_mm", "battery_ok", "msg_counter", "msg_repeat", "mic"])
def schou_72543_rain_decode(decoder, bitbuffer):
    # Full data is 3 rows, two are required for data validation
    if bitbuffer.num_rows < 2:
        return DECODE_ABORT_LENGTH

    # Check if the first 64 bits of at least two rows are alike
    row = bitbuffer.find_repeated_prefix(2, 64)
    if row < 0:
        return DECODE_ABORT_EARLY

    # Load bitbuffer data and validate checksum
    b = bitbuffer.bb[row]
    chk = b[7]  # Checksum as read
    sum_ = add_bytes(b, 7)  # Checksum as calculated

    # reduce false positives
    if sum_ == 0:
        return DECODE_ABORT_EARLY

    if chk != (sum_ & 0xff):
        decoder.log_bitrow(1, "schou_72543_rain_decode", b, 65,
                           "Checksum error, expected: %02x calculated: %02x" % (chk, sum_))
        return DECODE_FAIL_MIC

    # Decode message
    device_id = (b[0] << 8) | b[1]  # Assuming little endian, but it not important as the value is random
    battery_low = int((b[2] & 0x80) > 0)  # if one, battery is low
    message_repeat = int((b[2] & 0x40) > 0)  # if one, message is a repeat (startup after batteries are replaced)
    message_counter = (b[2] & 0x0e) >> 1  # 3 bit counter (rather than 4 bit incrementing by 2 each time)
    rain_mm = f32(((b[4] << 8) | b[3]) * f32(0.1))  # 0.0 to 6553.5 mm
    temperature_f = f32((((b[6] << 8) | b[5]) - 900) * f32(0.1))  # -40.0 to +158 degF

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Schou-72543",
        "id", "ID", DATA_INT, device_id,
        "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temperature_f,
        "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
        "battery_ok", "Battery_ok", DATA_INT, int(not battery_low),
        "msg_counter", "Counter", DATA_INT, message_counter,
        "msg_repeat", "Msg_repeat", DATA_INT, message_repeat,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
