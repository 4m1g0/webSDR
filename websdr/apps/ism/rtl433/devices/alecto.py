"""AlectoV1 Weather Sensor protocol (also Unitec W186-F, Ventus W155/W044, Oregon).

Ported from rtl_433 src/devices/alecto.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

PPM with pulse width 500 us, long gap 4000 us, short gap 2000 us, sync gap 9000 us. Message format (9 nibbles, 36 bits),
bytes need to be reversed before processing: temperature/humidity, rain, windspeed and wind direction/gust messages.
"""
from ..bit_util import f32, reverse8, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


def alecto_checksum(b):
    """Return 1 if the checksum passes and 0 if it fails."""
    csum = 0
    for i in range(4):
        tmp = reverse8(b[i])
        csum += (tmp & 0xf) + ((tmp & 0xf0) >> 4)
    csum = (csum + 0x7) if (b[1] & 0x7f) == 0x6c else (0xf - csum)
    csum = reverse8(((csum & 0xf) << 4) & 0xFF)
    return int(csum == (b[4] >> 4))


def bcd_decode8(x):
    return ((x & 0xF0) >> 4) * 10 + (x & 0x0F)


@device(key="alectov1", name="AlectoV1 Weather Sensor (Alecto WS3500 WS4500 Ventus W155/W044 Oregon)",
        modulation=OOK_PULSE_PPM, short_width=2000, long_width=4000, gap_limit=7000, reset_limit=10000,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "rain_mm", "wind_avg_m_s",
                "wind_max_m_s", "wind_dir_deg", "mic"])
def alectov1_callback(decoder, bitbuffer):
    bb = bitbuffer.bb
    b = bb[1]
    bits = bitbuffer.bits_per_row[1]
    if bits != 36:
        return DECODE_ABORT_LENGTH

    if (bb[1][0] != bb[5][0] or bb[2][0] != bb[6][0] or (bb[1][4] & 0xf) != 0 or (bb[5][4] & 0xf) != 0
            or bb[5][0] == 0 or bb[5][1] == 0):
        return DECODE_ABORT_EARLY

    if not alecto_checksum(bb[1]) or not alecto_checksum(bb[5]):
        decoder.log(1, "alectov1_callback", "AlectoV1 Checksum/Parity error")
        return DECODE_FAIL_MIC

    battery_low = (b[1] & 0x80) >> 7
    msg_type = (b[1] & 0x60) >> 5
    msg_rain = (b[1] & 0x0f) == 0x0c
    channel = (b[0] & 0xc) >> 2
    sensor_id = reverse8(b[0])

    if msg_type == 0x3 and not msg_rain:
        # Wind sensor
        skip = -1
        # Untested code written according to the specification, may not decode correctly
        if (b[1] & 0xe) == 0x8 and b[2] == 0:
            skip = 0
        elif (b[1] & 0xe) == 0xe:
            skip = 4  # According to supplied data!
        if skip >= 0:
            speed = float(reverse8(bb[1 + skip][3]))
            gust = float(reverse8(bb[5 + skip][3]))
            direction = (reverse8(bb[5 + skip][2]) << 1) | (bb[5 + skip][1] & 0x1)
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "AlectoV1-Wind",
                "id", "House Code", DATA_INT, sensor_id,
                "channel", "Channel", DATA_INT, channel,
                "battery_ok", "Battery", DATA_INT, int(not battery_low),
                "wind_avg_m_s", "Wind speed", DATA_FORMAT, "%.2f m/s", DATA_DOUBLE, speed * f32(0.2),
                "wind_max_m_s", "Wind gust", DATA_FORMAT, "%.2f m/s", DATA_DOUBLE, gust * f32(0.2),
                "wind_dir_deg", "Wind Direction", DATA_INT, direction,
                "mic", "Integrity", DATA_STRING, "CHECKSUM"))
            return 1
    elif msg_type == 0x3 and msg_rain:
        # Rain sensor
        rain_mm = float(f32(((reverse8(b[3]) << 8) | reverse8(b[2])) * f32(0.25)))
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "AlectoV1-Rain",
            "id", "House Code", DATA_INT, sensor_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "rain_mm", "Total Rain", DATA_FORMAT, "%.2f mm", DATA_DOUBLE, rain_mm,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    elif (msg_type != 0x3 and bb[2][0] == bb[3][0] and bb[3][0] == bb[4][0] and bb[4][0] == bb[5][0]
          and bb[5][0] == bb[6][0] and (bb[3][4] & 0xf) == 0 and (bb[5][4] & 0xf) == 0):
        temp_raw = s16((reverse8(b[1]) & 0xf0) | (reverse8(b[2]) << 8))  # sign-extend
        temp_c = f32((temp_raw >> 4) * f32(0.1))
        humidity = bcd_decode8(reverse8(b[3]))
        if humidity > 100:
            return DECODE_FAIL_SANITY  # detect false positive, prologue is also 36bits and sometimes detected as alecto
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "AlectoV1-Temperature",
            "id", "House Code", DATA_INT, sensor_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    return DECODE_FAIL_SANITY
