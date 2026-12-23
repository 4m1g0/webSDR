"""LaCrosse WS-2310 / WS-3600 433 Mhz Weather Station.

Ported from rtl_433 src/devices/lacrossews.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

- long pulse 1464 us, short pulse 368 us, fixed gap 1336 us
Packet Format is 53 bits / 13 nibbles: 0000, 1001 (WS-2310) or 0110 (WS-3600), type GPTT, id high, id low,
data types GWRH, parity TUU?, value1..3, ~value1, ~value2, checksum (nibble sum of nibbles 0-11).
"""
from ..bit_util import f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

LACROSSE_WS_BITLEN = 52


def lacrossews_detect(decoder, p_row, msg_nybbles, rowlen):
    parity = 0
    checksum = 0
    # Weather Station 2310 Packets
    if rowlen != LACROSSE_WS_BITLEN:
        return DECODE_ABORT_LENGTH
    if p_row[0] != 0x09 and p_row[0] != 0x06:
        return DECODE_ABORT_EARLY
    for i in range(LACROSSE_WS_BITLEN // 4):
        msg_nybbles[i] = 0
    # Move nybbles into a byte array. Compute parity and checksum at the same time.
    for i in range(LACROSSE_WS_BITLEN):
        rbyte_no = i // 8
        rbit_no = 7 - (i % 8)
        mnybble_no = i // 4
        mbit_no = 3 - (i % 4)
        bit = 1 if (p_row[rbyte_no] & (1 << rbit_no)) else 0
        msg_nybbles[mnybble_no] |= bit << mbit_no
        if i == 9 or (27 <= i <= 39):
            parity += bit
    for i in range(12):
        checksum = (checksum + msg_nybbles[i]) & 0xFF
    checksum &= 0x0F
    checksum_ok = (msg_nybbles[7] == (msg_nybbles[10] ^ 0xF) and msg_nybbles[8] == (msg_nybbles[11] ^ 0xF)
                   and (parity & 0x1) == 0x1 and checksum == msg_nybbles[12])
    if not checksum_ok:
        decoder.log_bitrow(2, "lacrossews_detect", msg_nybbles, LACROSSE_WS_BITLEN,
                           "LaCrosse Packet Validation Failed error: Checksum Comp. %d != Recv. %d, Parity %d" % (
                               checksum, msg_nybbles[12], parity))
        return DECODE_FAIL_MIC
    return 1


@device(key="lacrossews", name="LaCrosse WS-2310 / WS-3600 Weather Station", modulation=OOK_PULSE_PWM,
        short_width=368, long_width=1464, reset_limit=8000,
        fields=["model", "id", "temperature_C", "humidity", "rain_mm", "wind_avg_m_s", "wind_max_m_s", "wind_dir_deg"])
def lacrossews_callback(decoder, bitbuffer):
    events = 0
    msg_nybbles = bytearray(LACROSSE_WS_BITLEN // 4 + 1)
    for row in range(bitbuffer.num_rows):
        # break out the message nybbles into separate bytes
        if lacrossews_detect(decoder, bitbuffer.bb[row], msg_nybbles, bitbuffer.bits_per_row[row]) <= 0:
            continue  # DECODE_ABORT_EARLY
        ws_id = ((msg_nybbles[0] << 4) + msg_nybbles[1]) & 0xFF
        msg_type = ((msg_nybbles[2] >> 1) & 0x4) + (msg_nybbles[2] & 0x3)
        sensor_id = ((msg_nybbles[3] << 4) + msg_nybbles[4]) & 0xFF
        msg_value_bcd = msg_nybbles[7] * 100 + msg_nybbles[8] * 10 + msg_nybbles[9]
        msg_value_bcd2 = msg_nybbles[7] * 10 + msg_nybbles[8]
        msg_value_bin = msg_nybbles[7] * 256 + msg_nybbles[8] * 16 + msg_nybbles[9]
        if msg_type == 0:  # Temperature
            if ws_id == 0x6:
                temp_c = f32((msg_value_bcd - 400) * f32(0.1))
            else:
                temp_c = f32((msg_value_bcd - 300) * f32(0.1))
            decoder.output_data(data_make(
                "model", "", DATA_COND, ws_id == 0x6, DATA_STRING, "LaCrosse-WS3600",
                "model", "", DATA_COND, ws_id != 0x6, DATA_STRING, "LaCrosse-WS2310",
                "id", "", DATA_INT, sensor_id,
                "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c))
            events += 1
        elif msg_type == 1:  # Humidity
            if msg_nybbles[7] == 0xA and msg_nybbles[8] == 0xA:
                decoder.logf(1, "lacrossews_callback", "LaCrosse WS %02X-%02X: Humidity Error", ws_id, sensor_id)
                continue
            decoder.output_data(data_make(
                "model", "", DATA_COND, ws_id == 0x6, DATA_STRING, "LaCrosse-WS3600",
                "model", "", DATA_COND, ws_id != 0x6, DATA_STRING, "LaCrosse-WS2310",
                "id", "", DATA_INT, sensor_id,
                "humidity", "Humidity", DATA_INT, msg_value_bcd2))
            events += 1
        elif msg_type == 2:  # Rain
            rain_mm = f32(f32(0.5180) * msg_value_bin)
            decoder.output_data(data_make(
                "model", "", DATA_COND, ws_id == 0x6, DATA_STRING, "LaCrosse-WS3600",
                "model", "", DATA_COND, ws_id != 0x6, DATA_STRING, "LaCrosse-WS2310",
                "id", "", DATA_INT, sensor_id,
                "rain_mm", "Rainfall", DATA_FORMAT, "%.2f mm", DATA_DOUBLE, rain_mm))
            events += 1
        elif msg_type in (3, 7):  # Wind, Gust
            wind_dir = f32(msg_nybbles[9] * f32(22.5))
            wind_spd = f32((msg_nybbles[7] * 16 + msg_nybbles[8]) * f32(0.1))
            if msg_nybbles[7] == 0xF and msg_nybbles[8] == 0xE:
                decoder.logf(1, "lacrossews_callback", "WS %02X-%02X: %s Not Connected", ws_id, sensor_id,
                             "Wind" if msg_type == 3 else "Gust")
                continue
            decoder.output_data(data_make(
                "model", "", DATA_COND, ws_id == 0x6, DATA_STRING, "LaCrosse-WS3600",
                "model", "", DATA_COND, ws_id != 0x6, DATA_STRING, "LaCrosse-WS2310",
                "id", "", DATA_INT, sensor_id,
                "wind_avg_m_s", "Wind speed", DATA_COND, msg_type == 3, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, wind_spd,
                "wind_max_m_s", "Gust speed", DATA_COND, msg_type != 3, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, wind_spd,
                "wind_dir_deg", "Direction", DATA_DOUBLE, wind_dir))
            events += 1
        else:
            decoder.logf(1, "lacrossews_callback", "WS %02X-%02X: Unknown data type %d, bcd %d bin %d\n", ws_id,
                         sensor_id, msg_type, msg_value_bcd, msg_value_bin)
            # C counts this as an event although no data is output; not counted here (nothing to report).
    return events
