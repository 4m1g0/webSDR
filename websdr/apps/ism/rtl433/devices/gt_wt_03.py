"""Globaltronics GT-WT-03 sensor on 433.92MHz.

Ported from rtl_433 src/devices/gt_wt_03.c (GPL-2.0-or-later), Copyright (C) 2019 Christian W. Zuckschwerdt
<zany@triq.net>.

Data layout: ``TYP IIIIIIII HHHHHHHH BMCCTTTT TTTTTTTT XXXXXXXX`` (41 bits, checksum: xor shifting key per byte).
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


def chk_rollbyte(message, bytes_, gen):
    sum_ = 0
    for k in range(bytes_):
        data = message[k]
        key = gen
        for i in range(7, -1, -1):
            # XOR key into sum if data bit is set
            if (data >> i) & 1:
                sum_ ^= key & 0xff

            # roll the key right
            key = key >> 1
    return sum_


@device(key="gt_wt_03", name="Globaltronics GT-WT-03 Sensor", modulation=OOK_PULSE_PWM, short_width=256,
        long_width=625, sync_width=855, gap_limit=1000, reset_limit=61000,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "button", "mic"])
def gt_wt_03_decode(decoder, bitbuffer):
    row = 0

    # nominal 1 row or 23 rows, require more than half to match
    if bitbuffer.num_rows > 1:
        row = bitbuffer.find_repeated_row(bitbuffer.num_rows // 2 + 1, 41)

    if row < 0:
        return DECODE_ABORT_LENGTH

    if bitbuffer.bits_per_row[row] != 41:
        return DECODE_ABORT_LENGTH

    bitbuffer.invert()
    b = bitbuffer.bb[row]

    if not (b[0] or b[1] or b[2] or b[3] or b[4]):  # exclude all zeros
        return DECODE_ABORT_EARLY

    # accept only correct checksum
    chk = chk_rollbyte(b, 4, 0x3100) ^ b[4] ^ 0x2d
    if chk:
        decoder.log_bitrow(1, "gt_wt_03_decode", b, 5, "Invalid checksum ")
        return DECODE_FAIL_MIC

    sensor_id = b[0]                            # 8 bits
    battery_low = (b[2] >> 7) & 1               # 1 bits
    button_pressed = (b[2] >> 6) & 1            # 1 bits
    channel = (b[2] >> 4) & 3                   # 2 bits
    temp_raw = s16(((b[2] & 0x0f) << 12) | (b[3] << 4))  # uses sign extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))

    # The sensor's specified temperature range is -50.0 C to 70.0 C, plus the -50.1 C (Lo) and 70.1 C (Hi)
    # out-of-range indicator readings.
    if temp_c <= f32(-50.2) or temp_c >= f32(70.2):
        decoder.logf(2, "gt_wt_03_decode", "temperature sanity check failed: %.1f C", temp_c)
        return DECODE_FAIL_SANITY

    # Values outside the measurable humidity range use exact LL/HH sentinels.
    humidity_raw = b[1]  # extract 8 bits humidity
    if humidity_raw != 10 and humidity_raw != 110 and (humidity_raw < 20 or humidity_raw > 95):
        decoder.logf(2, "gt_wt_03_decode", "invalid humidity value: %d", humidity_raw)
        return DECODE_FAIL_SANITY
    humidity = humidity_raw
    if humidity_raw == 10:
        humidity = 0
    elif humidity_raw == 110:
        humidity = 100

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "GT-WT03",
        "id", "ID Code", DATA_INT, sensor_id,
        "channel", "Channel", DATA_INT, channel + 1,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%.0f %%", DATA_DOUBLE, float(humidity),
        "button", "Button", DATA_INT, button_pressed,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
