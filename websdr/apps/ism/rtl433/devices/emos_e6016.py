"""EMOS E6016 weatherstation with DCF77, EMOS E6018 temperature/humidity sensor.

Ported from rtl_433 src/devices/emos_e6016.c (GPL-2.0-or-later), Copyright (C) 2022 Dirk Utke-Woehlke.

OOK PWM, inverted, 120 bit rows repeated: PP PP PP II VK KK KK KK CT TT HH SS DF XX RR (preamble, id, variant,
datetime, channel, temperature, humidity, wind speed, wind direction, flags, checksum, repeat counter).
Raw data: {120} 55 5a 7c 00 6a a5 60 e7 3f 36 da ff 5d 38 ff
"""
from ..bit_util import add_bytes, f32, s16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


# n=EMOS-E6016,m=OOK_PWM,s=280,l=796,r=804,g=0,t=0,y=1836,rows>=3,bits=120
@device(key="emos_e6016", name="EMOS E6016 weatherstation with DCF77, EMOS E6018 temperature/humidity sensor",
        modulation=OOK_PULSE_PWM, short_width=280, long_width=796, gap_limit=3000, reset_limit=850,
        sync_width=1836,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "wind_avg_m_s",
                "wind_dir_deg", "radio_clock", "mic"])
def emos_e6016_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_prefix(3, 120 - 8)  # ignores the repeat byte
    if row < 0:
        decoder.log(2, "emos_e6016_decode", "Repeated row fail")
        return DECODE_ABORT_EARLY
    decoder.logf(2, "emos_e6016_decode", "Found row: %d", row)

    b = bitbuffer.bb[row]

    # we expect 120 bits
    if bitbuffer.bits_per_row[row] != 120:
        decoder.log(2, "emos_e6016_decode", "Length check fail")
        return DECODE_ABORT_LENGTH

    # model check 55 5a 7c
    if b[0] != 0x55 or b[1] != 0x5a or b[2] != 0x7c:
        decoder.log(2, "emos_e6016_decode", "Model check fail")
        return DECODE_ABORT_EARLY

    bitbuffer.invert()

    # check checksum
    if (add_bytes(b, 13) & 0xff) != b[13]:
        decoder.log(2, "emos_e6016_decode", "Checksum fail")
        return DECODE_FAIL_MIC

    id_ = b[3]
    variant = (b[4] >> 6) & 0x3  # 0: E6018 (no wind, fake clock), 2: E6016
    is_e6018 = int(variant != 2)
    battery = (b[12] >> 2) & 0x1
    dcf77 = ((b[4] & 0x3f) << 26) | (b[5] << 18) | (b[6] << 10) | (b[7] << 2) | (b[8] >> 6)
    dcf77_sec = (dcf77 >> 0) & 0x3f
    dcf77_min = (dcf77 >> 6) & 0x3f
    dcf77_hour = (dcf77 >> 12) & 0x1f
    dcf77_day = (dcf77 >> 17) & 0x1f
    dcf77_mth = (dcf77 >> 22) & 0x0f
    dcf77_year = (dcf77 >> 26) & 0x3f
    channel = ((b[8] >> 4) & 0x3) + 1
    temp_raw = s16(((b[8] & 0x0f) << 12) | (b[9] << 4))  # use sign extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))
    humidity = b[10]
    speed_ms = f32(b[11] * f32(0.295))
    dir_raw = (b[12] & 0xf0) >> 4
    dir_deg = f32(dir_raw * f32(22.5))

    dcf77_str = "%4d-%02d-%02dT%02d:%02d:%02d" % (dcf77_year + 2000, dcf77_mth, dcf77_day, dcf77_hour, dcf77_min,
                                                 dcf77_sec)

    data = data_make(
        "model", "", DATA_COND, not is_e6018, DATA_STRING, "EMOS-E6016",
        "model", "", DATA_COND, is_e6018, DATA_STRING, "EMOS-E6018",
        "id", "House Code", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery_OK", DATA_INT, battery,
        "temperature_C", "Temperature_C", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u", DATA_INT, humidity,
        "wind_avg_m_s", "WindSpeed m_s", DATA_COND, not is_e6018, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, speed_ms,
        "wind_dir_deg", "Wind direction", DATA_COND, not is_e6018, DATA_FORMAT, "%.1f", DATA_DOUBLE, dir_deg,
        "radio_clock", "Radio Clock", DATA_COND, not is_e6018, DATA_STRING, dcf77_str,
        "mic", "Integrity", DATA_STRING, "CHECKSUM",
        None)
    decoder.output_data(data)
    return 1
