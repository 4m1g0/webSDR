"""GT-WT-02 sensor on 433.92MHz (ALDI Globaltronics).

Ported from rtl_433 src/devices/gt_wt_02.c (GPL-2.0-or-later), Copyright (C) 2019 Christian W. Zuckschwerdt
<zany@triq.net>, original implementation 2015 Paul Ortyl.

Frame: ``TYP IIIIIIII BMCCTTTT TTTTTTTT HHHHHHHX XXXXX`` (id, battery, manual send, channel, 12 bit temperature,
7 bit humidity, checksum = sum of nibbles modulo 64). A Lidl AURIO has two extra bits in front (39 bit rows).
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


def gt_wt_02_process_row(decoder, bitbuffer, row):
    b = bitbuffer.bb[row]

    if bitbuffer.bits_per_row[row] == 39:
        shifted = bytearray(5)
        bitbuffer.extract_bytes(row, 2, shifted, 37)
        b = shifted
    elif bitbuffer.bits_per_row[row] != 37:
        return 0  # DECODE_ABORT_LENGTH

    if not (b[0] or b[1] or b[2] or b[3] or b[4]):  # exclude all zeros
        return 0  # DECODE_ABORT_EARLY

    # sum 8 nibbles (use 31 bits, the last one fill with 0 on 32nd bit)
    sum_nibbles = ((b[0] >> 4) + (b[0] & 0xF)
                   + (b[1] >> 4) + (b[1] & 0xF)
                   + (b[2] >> 4) + (b[2] & 0xF)
                   + (b[3] >> 4) + (b[3] & 0xe))

    # put last 6 bits into a number
    checksum = ((b[3] & 1) << 5) + (b[4] >> 3)

    # accept only correct checksums, (sum of nibbles modulo 64)
    if (sum_nibbles & 0x3F) != checksum:
        return 0  # DECODE_FAIL_MIC

    sensor_id = b[0]                            # 8 bits
    battery_low = (b[1] >> 7) & 1               # 1 bits
    button_pressed = (b[1] >> 6) & 1            # 1 bits
    channel = (b[1] >> 4) & 3                   # 2 bits
    temp_raw = s16(((b[1] & 0x0f) << 12) | (b[2] << 4))  # uses sign extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))

    if channel > 2:
        decoder.log(2, "gt_wt_02_process_row", "invalid channel code")
        return 0  # DECODE_FAIL_SANITY

    # The sensor's specified temperature range is -20 C to 60 C.
    if temp_c < -20.0 or temp_c > 60.0:
        decoder.logf(2, "gt_wt_02_process_row", "temperature sanity check failed: %.1f C", temp_c)
        return 0  # DECODE_FAIL_SANITY

    # Values outside the measurable humidity range use exact LL/HH sentinels.
    humidity_raw = b[3] >> 1
    if humidity_raw != 10 and humidity_raw != 110 and (humidity_raw < 20 or humidity_raw > 90):
        decoder.logf(2, "gt_wt_02_process_row", "invalid humidity value: %d", humidity_raw)
        return 0  # DECODE_FAIL_SANITY
    humidity = humidity_raw
    if humidity_raw == 10:
        humidity = 0
    elif humidity_raw == 110:
        humidity = 100

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "GT-WT02",
        "id", "ID Code", DATA_INT, sensor_id,
        "channel", "Channel", DATA_INT, channel + 1,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%.0f %%", DATA_DOUBLE, float(humidity),
        "button", "Button ", DATA_INT, button_pressed,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


@device(key="gt_wt_02", name="Globaltronics GT-WT-02 Sensor", modulation=OOK_PULSE_PPM, short_width=2500,
        long_width=5000, gap_limit=8000, reset_limit=12000,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "button", "mic"])
def gt_wt_02_decode(decoder, bitbuffer):
    # A transmission contains at least a payload row and a framing row.
    if bitbuffer.num_rows < 2:
        return DECODE_ABORT_LENGTH

    counter = 0
    # iterate through all rows, return on first successful
    row = 0
    while row < bitbuffer.num_rows and not counter:
        counter += gt_wt_02_process_row(decoder, bitbuffer, row)
        row += 1
    return counter
