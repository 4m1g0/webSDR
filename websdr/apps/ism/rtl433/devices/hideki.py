"""HIDEKI TS04 Temperature, Humidity, Wind and Rain Sensor.

Ported from rtl_433 src/devices/hideki.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import crc8, f32, parity8, reflect_bytes, xor_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_DMC)
from ..output import data_make
from ..registry import device

HIDEKI_MAX_BYTES_PER_ROW = 14
HIDEKI_UNKNOWN, HIDEKI_TEMP, HIDEKI_TS04, HIDEKI_WIND, HIDEKI_RAIN = range(5)
_WD = (0, 15, 13, 14, 9, 10, 12, 11, 1, 2, 4, 3, 8, 7, 5, 6)
_AD = (0, 1, -1, 2)  # i.e. None, CW, CCW, invalid


@device(key="hideki_ts04", name="HIDEKI TS04 Temperature, Humidity, Wind and Rain Sensor", modulation=OOK_PULSE_DMC,
        short_width=520, long_width=1040, reset_limit=4000, tolerance=240,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "wind_avg_mi_h", "wind_max_mi_h",
                "wind_approach", "wind_dir_deg", "rain_mm", "mic"])
def hideki_ts04_decode(decoder, bitbuffer):
    ret = 0
    for row in range(bitbuffer.num_rows):
        # Expect 8, 9, 10, or 14 unstuffed bytes, allow up to 4 missing bits
        unstuffed_len = (bitbuffer.bits_per_row[row] + 4) // 9
        if unstuffed_len == 14:
            sensortype = HIDEKI_WIND
        elif unstuffed_len == 10:
            sensortype = HIDEKI_TS04
        elif unstuffed_len == 9:
            sensortype = HIDEKI_RAIN
        elif unstuffed_len == 8:
            sensortype = HIDEKI_TEMP
        else:
            ret = DECODE_ABORT_LENGTH
            continue
        unstuffed_len -= 1  # exclude sync

        b = bitbuffer.bb[row]

        # Expect a start (not inverted) of 00000110 1, but allow missing bits
        sync = b[0] << 1 | b[1] >> 7
        startpos = -1
        for i in range(4):
            if sync == 0x0d:
                startpos = 9 - i
                break
            sync >>= 1
        if startpos < 0:
            ret = DECODE_ABORT_EARLY
            continue

        # Invert all bits
        bitbuffer.invert()

        packet = [0] * HIDEKI_MAX_BYTES_PER_ROW

        # Strip (unstuff) and check parity bit
        unstuff_error = 0
        for i in range(unstuffed_len):
            offset = startpos + i * 9
            packet[i] = ((b[offset // 8] << (offset % 8)) | (b[offset // 8 + 1] >> (8 - offset % 8))) & 0xFF
            parity = (b[offset // 8 + 1] >> (7 - offset % 8)) & 1
            if parity != parity8(packet[i]):
                decoder.logf(1, "hideki_ts04_decode", "Parity error at %d", i)
                ret = DECODE_FAIL_MIC
                unstuff_error = i
                break
        if unstuff_error:
            continue

        # XOR check all bytes
        if xor_bytes(packet, unstuffed_len - 1):
            decoder.log(1, "hideki_ts04_decode", "XOR error")
            ret = DECODE_FAIL_MIC
            continue

        # CRC-8 poly=0x07 init=0x00
        if crc8(packet, unstuffed_len, 0x07, 0x00):
            decoder.log(1, "hideki_ts04_decode", "CRC error")
            ret = DECODE_FAIL_MIC
            continue

        # Reflect LSB first to LSB last
        reflect_bytes(packet, unstuffed_len)

        pkt_len = (packet[1] >> 1) & 0x1f
        if pkt_len + 2 != unstuffed_len:
            decoder.log(1, "hideki_ts04_decode", "LEN error")
            ret = DECODE_ABORT_LENGTH
            continue

        channel = (packet[0] >> 5) & 0x0F
        if channel >= 5:
            channel -= 1
        rc = packet[0] & 0x0F
        temp = (packet[4] & 0x0F) * 100 + ((packet[3] & 0xF0) >> 4) * 10 + (packet[3] & 0x0F)
        if ((packet[4] >> 7) & 1) == 0:
            temp = -temp
        battery_ok = (packet[4] >> 6) & 1

        if sensortype == HIDEKI_TS04:
            humidity = ((packet[5] & 0xF0) >> 4) * 10 + (packet[5] & 0x0F)
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "Hideki-TS04",
                "id", "Rolling Code", DATA_INT, rc,
                "channel", "Channel", DATA_INT, channel,
                "battery_ok", "Battery", DATA_INT, battery_ok,
                "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, f32(temp / f32(10.0)),
                "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
                "mic", "Integrity", DATA_STRING, "CRC"))
            return 1
        if sensortype == HIDEKI_WIND:
            wind_direction = _WD[(packet[10] & 0xF0) >> 4] * 225
            wind_speed = (packet[8] & 0x0F) * 100 + (packet[7] >> 4) * 10 + (packet[7] & 0x0F)
            gust_speed = (packet[9] >> 4) * 100 + (packet[9] & 0x0F) * 10 + (packet[8] >> 4)
            wind_approach = _AD[(packet[10] >> 2) & 0x03]
            f01 = f32(0.1)
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "Hideki-Wind",
                "id", "Rolling Code", DATA_INT, rc,
                "channel", "Channel", DATA_INT, channel,
                "battery_ok", "Battery", DATA_INT, battery_ok,
                "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, f32(temp * f01),
                "wind_avg_mi_h", "Wind Speed", DATA_FORMAT, "%.2f mi/h", DATA_DOUBLE, f32(wind_speed * f01),
                "wind_max_mi_h", "Gust Speed", DATA_FORMAT, "%.2f mi/h", DATA_DOUBLE, f32(gust_speed * f01),
                "wind_approach", "Wind Approach", DATA_INT, wind_approach,
                "wind_dir_deg", "Wind Direction", DATA_FORMAT, "%.1f", DATA_DOUBLE, f32(wind_direction * f01),
                "mic", "Integrity", DATA_STRING, "CRC"))
            return 1
        if sensortype == HIDEKI_TEMP:
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "Hideki-Temperature",
                "id", "Rolling Code", DATA_INT, rc,
                "channel", "Channel", DATA_INT, channel,
                "battery_ok", "Battery", DATA_INT, battery_ok,
                "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, f32(temp * f32(0.1)),
                "mic", "Integrity", DATA_STRING, "CRC"))
            return 1
        if sensortype == HIDEKI_RAIN:
            rain_units = (packet[4] << 8) | packet[3]
            battery_ok = (packet[1] >> 6) & 1
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "Hideki-Rain",
                "id", "Rolling Code", DATA_INT, rc,
                "channel", "Channel", DATA_INT, channel,
                "battery_ok", "Battery", DATA_INT, battery_ok,
                "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, f32(rain_units * f32(0.7)),
                "mic", "Integrity", DATA_STRING, "CRC"))
            return 1
        # unknown sensor type
        return DECODE_FAIL_SANITY
    return ret
