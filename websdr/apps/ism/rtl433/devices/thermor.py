"""Thermor DG950 weather station.

Ported from rtl_433 src/devices/thermor.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

RF raw signal: 96 synchro pulses, 13 x [gap, start 1 bit 0, 8 bit]; all bytes are reflected/reverse8.
"""
from ..bit_util import f32, reflect_bytes
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

WIND_DIR_DEGR = (157, 45, 135, 67, 180, 22, 112, 90, 225, 337, 247, 315, 202, 0, 270, 292)


@device(key="thermor", name="Thermor DG950 weather station", modulation=OOK_PULSE_PWM, short_width=680,
        long_width=2100, sync_width=1438, gap_limit=3000, reset_limit=8000,
        fields=["model", "id", "temperature_C", "wind_avg_km_h", "rain_rate_mm_h", "wind_dir_deg", "wind_ratio",
                "wind_coef", "pairing", "mic"])
def thermor_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 13:
        return DECODE_ABORT_EARLY

    b = bytearray(13)
    tmp = bytearray(1)

    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] != 9:
            return DECODE_ABORT_EARLY
        # test is start bit = 0
        if (bitbuffer.bb[row][0] & 0x80) != 0:
            return DECODE_ABORT_EARLY
        # extract only the 8 bit, ignore the start bit 0
        bitbuffer.extract_bytes(row, 1, tmp, 8)
        b[row] = tmp[0]
    # Test if Sync/pairing or normal signal
    reflect_bytes(b, 13)
    decoder.log_bitrow(1, "thermor_decode", b, len(b) * 8, "Reflected")

    # sync pairing mode
    if (b[0] == 0xff and b[1] == b[2] and b[1] == b[4] and b[1] == b[5] and b[1] == b[6] and b[1] == b[7]
            and b[1] == b[8] and b[1] == b[10]):
        new_id = ~b[1] & 0xff
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Thermor-DG950",
            "id", "", DATA_FORMAT, "%d", DATA_INT, new_id,
            "pairing", "Pairing?", DATA_INT, 1,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1

    decoder.logf(2, "thermor_decode", "Start decode ...")
    wind_ratio = 0.0
    have_rain = 0
    have_wdir = 0
    have_wspd = 0
    wind_dir_d = 0
    wind_speed_kmh = 0.0

    id_ = ~b[0] & 0xff
    decoder.logf(1, "thermor_decode", "ID %d", id_)

    # Temp Checksum
    temp_chk = (b[1] + b[10]) & 0xff
    if (temp_chk + 1) != (b[3] & 0xff):
        decoder.logf(2, "thermor_decode", "Temp Check Sum failed %d %d", temp_chk, b[3] & 0xff)
        return DECODE_ABORT_EARLY

    temp_int = float(b[1] - 195)
    temp_dec = f32((b[10] - 245) * f32(0.1))
    temp_c = f32(temp_int + temp_dec)
    decoder.logf(2, "thermor_decode", "Temp %f", temp_c)

    # Test if valid rain
    rain_rate1 = ~b[2] & 0xff
    rain_rate2 = (~b[12] & 0xff) - 7
    # Rain check
    if rain_rate1 != rain_rate2:
        decoder.log(2, "thermor_decode", "Rain Check failed")
        return DECODE_ABORT_EARLY
    have_rain = 1
    decoder.logf(1, "thermor_decode", "Rain check passed ...")

    # Test if valid wind direction
    if b[4] != 0xff and b[5] != 0xff:
        if b[4] != b[5]:
            decoder.log(2, "thermor_decode", "Wind Direction Check failed")
            return DECODE_ABORT_EARLY
        wind_dir_d = WIND_DIR_DEGR[b[4] & 0x0f]
        have_wdir = 1

    # Wind speed check sum
    wind_chk = (~b[6] + ~b[7] + ~b[8]) & 0xff
    if wind_chk != (~b[9] & 0xff):
        decoder.logf(2, "thermor_decode", "Wind Check Sum failed %d %d", wind_chk, ~b[9] & 0xff)
        return DECODE_ABORT_EARLY
    decoder.logf(2, "thermor_decode", "Wind Speed check passed ...")
    if b[8] != 0xff:
        wind_speed_raw = ((~b[6] & 0xff) | ((~b[7] & 0xff) << 8)) & 0xFFFF
        wind_coef = ~b[8] & 0xff
        if wind_speed_raw < 256:
            wind_ratio = f32((wind_speed_raw * -0.0001746) + 0.155)
        else:
            wind_ratio = f32(0.11)
        wind_speed_kmh = f32(wind_ratio * (wind_speed_raw - wind_coef + 45))
        if wind_speed_kmh < 0:
            wind_speed_kmh = 0.0
        have_wspd = 1
        decoder.logf(2, "thermor_decode", "Wind Speed calc passed ...")

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Thermor-DG950",
        "id", "", DATA_FORMAT, "%d", DATA_INT, id_,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "rain_rate_mm_h", "Rain Rate", DATA_COND, have_rain, DATA_FORMAT, "%.1f mm/h", DATA_DOUBLE,
        f32(rain_rate1 * f32(0.1)),
        "wind_dir_deg", "Wind Direction", DATA_COND, have_wdir, DATA_INT, wind_dir_d,
        "wind_avg_km_h", "Wind avg speed", DATA_COND, have_wspd, DATA_FORMAT, "%.1f km/h", DATA_DOUBLE,
        wind_speed_kmh,
        "pairing", "Pairing?", DATA_INT, 0,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
