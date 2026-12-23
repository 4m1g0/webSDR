"""Bresser Weather Center 7-in-1 and Air quality sensors (PM2.5/PM10, CO2, HCHO/VOC, 3-in-1, 8-in-1).

Ported from rtl_433 src/devices/bresser_7in1.c (GPL-2.0-or-later), Copyright (C) 2019 Christian W. Zuckschwerdt <zany@triq.net>.
"""
from ..bit_util import f32, lfsr_digest16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

SENSOR_TYPE_WEATHER = 1
SENSOR_TYPE_AIR_PM = 8
SENSOR_TYPE_CO2 = 10
SENSOR_TYPE_HCHO_VOC = 11
SENSOR_TYPE_WEATHER3 = 12
SENSOR_TYPE_WEATHER8 = 13


@device(key="bresser_7in1",
        name="Bresser Weather Center 7-in-1, Air Quality PM2.5/PM10 7009970, CO2 7009977, HCHO/VOC 7009978 sensors",
        modulation=FSK_PULSE_PCM, short_width=124, long_width=124, reset_limit=25000,
        fields=["model", "id", "channel", "startup", "temperature_C", "humidity", "wind_max_m_s", "wind_avg_m_s",
                "wind_dir_deg", "rain_mm", "light_klx", "light_lux", "uvi", "temperature_1_C", "pm2_5_ug_m3",
                "pm10_0_ug_m3", "battery_ok", "co2_ppm", "hcho_ppb", "voc_level", "mic"])
def bresser_7in1_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xaa, 0xaa, 0xaa, 0x2d, 0xd4])
    msg = bytearray(25)

    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < 240 - 80:
        decoder.logf(2, "bresser_7in1_decode", "to few bits (%u)", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_LENGTH  # unrecognized

    start_pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    start_pos += len(preamble_pattern) * 8

    if start_pos >= bitbuffer.bits_per_row[0]:
        decoder.log(2, "bresser_7in1_decode", "preamble not found")
        return DECODE_ABORT_EARLY  # no preamble found
    if start_pos + 21 * 8 >= bitbuffer.bits_per_row[0]:
        decoder.logf(2, "bresser_7in1_decode", "message too short (%u)", bitbuffer.bits_per_row[0] - start_pos)
        return DECODE_ABORT_LENGTH  # message too short

    bitbuffer.extract_bytes(0, start_pos, msg, len(msg) * 8)
    decoder.log_bitrow(2, "bresser_7in1_decode", msg, len(msg) * 8, "MSG")

    if msg[21] == 0x00:
        return DECODE_FAIL_SANITY

    s_type = msg[6] >> 4
    nstartup = (msg[6] & 0x08) >> 3
    chan = msg[6] & 0x07

    # data whitening
    for i in range(len(msg)):
        msg[i] ^= 0xaa
    decoder.log_bitrow(2, "bresser_7in1_decode", msg, len(msg) * 8, "XOR")

    # LFSR-16 digest, generator 0x8810 key 0xba95 final xor 0x6df1
    chk = (msg[0] << 8) | msg[1]
    digest = lfsr_digest16(msg[2:], 23, 0x8810, 0xba95)
    if (chk ^ digest) != 0x6df1:
        decoder.logf(2, "bresser_7in1_decode", "Digest check failed %04x vs %04x (%04x)", chk, digest, chk ^ digest)
        return DECODE_FAIL_MIC

    id_ = (msg[2] << 8) | msg[3]
    flags = msg[15] & 0x0f
    battery_low = (flags & 0x06) == 0x06

    if s_type in (SENSOR_TYPE_WEATHER, SENSOR_TYPE_WEATHER3, SENSOR_TYPE_WEATHER8):
        wdir = (msg[4] >> 4) * 100 + (msg[4] & 0x0f) * 10 + (msg[5] >> 4)
        wgst_raw = (msg[7] >> 4) * 100 + (msg[7] & 0x0f) * 10 + (msg[8] >> 4)
        wavg_raw = (msg[8] & 0x0f) * 100 + (msg[9] >> 4) * 10 + (msg[9] & 0x0f)
        rain_raw = ((msg[10] >> 4) * 100000 + (msg[10] & 0x0f) * 10000 + (msg[11] >> 4) * 1000
                    + (msg[11] & 0x0f) * 100 + (msg[12] >> 4) * 10 + (msg[12] & 0x0f) * 1)  # 6 digits
        rain_mm = f32(rain_raw * f32(0.1))
        temp_raw = (msg[14] >> 4) * 100 + (msg[14] & 0x0f) * 10 + (msg[15] >> 4)
        temp_c = f32(temp_raw * f32(0.1))

        if temp_raw > 600:
            temp_c = f32((temp_raw - 1000) * f32(0.1))
        humidity = (msg[16] >> 4) * 10 + (msg[16] & 0x0f)
        lght_raw = ((msg[17] >> 4) * 100000 + (msg[17] & 0x0f) * 10000 + (msg[18] >> 4) * 1000
                    + (msg[18] & 0x0f) * 100 + (msg[19] >> 4) * 10 + (msg[19] & 0x0f))
        uv_raw = (msg[20] >> 4) * 100 + (msg[20] & 0x0f) * 10 + (msg[21] >> 4)

        light_klx = f32(lght_raw * f32(0.001))  # TODO: remove this
        light_lux = float(lght_raw)
        uv_index = f32(uv_raw * f32(0.1))

        # 3-in-1 (type 12) features Temp/Hum/Rain only
        wind_light_ok = s_type != SENSOR_TYPE_WEATHER3

        tglobe_ok = False
        tglobe_c = 0.0
        if s_type == SENSOR_TYPE_WEATHER8:
            # Globe thermometer temperature, only present in the 8-in-1 sensor
            if (msg[23] >> 4) < 10:
                tglobe_ok = True
                tglobe_c = f32(((msg[22] >> 4) * 10 + (msg[22] & 0x0f)) + f32((msg[23] >> 4) * f32(0.1)))

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Bresser-7in1",
            "id", "", DATA_INT, id_,
            "startup", "Startup", DATA_COND, not nstartup, DATA_INT, int(not nstartup),
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_INT, humidity,
            "wind_max_m_s", "Wind Gust", DATA_COND, wind_light_ok, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE,
            f32(wgst_raw * f32(0.1)),
            "wind_avg_m_s", "Wind Speed", DATA_COND, wind_light_ok, DATA_FORMAT, "%.1f m/s", DATA_DOUBLE,
            f32(wavg_raw * f32(0.1)),
            "wind_dir_deg", "Direction", DATA_COND, wind_light_ok, DATA_INT, wdir,
            "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
            "light_klx", "Light", DATA_COND, wind_light_ok, DATA_FORMAT, "%.3f klx", DATA_DOUBLE, light_klx,
            "light_lux", "Light", DATA_COND, wind_light_ok, DATA_FORMAT, "%.3f lux", DATA_DOUBLE, light_lux,
            "uvi", "UV Index", DATA_COND, wind_light_ok, DATA_FORMAT, "%.1f", DATA_DOUBLE, uv_index,
            "temperature_1_C", "Globe Temp", DATA_COND, tglobe_ok, DATA_FORMAT, "%.1f C", DATA_DOUBLE, tglobe_c,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1

    elif s_type == SENSOR_TYPE_AIR_PM:
        pm_2_5 = (msg[10] & 0x0f) * 1000 + (msg[11] >> 4) * 100 + (msg[11] & 0x0f) * 10 + (msg[12] >> 4)
        pm_10 = (msg[12] & 0x0f) * 1000 + (msg[13] >> 4) * 100 + (msg[13] & 0x0f) * 10 + (msg[14] >> 4)
        pm_2_5_init = (msg[10] & 0x0f) == 0x0f
        pm_10_init = (msg[12] & 0x0f) == 0x0f

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Bresser-7in1",  # should be Bresser-Air-PM
            "id", "", DATA_INT, id_,
            "channel", "", DATA_INT, chan,
            "startup", "Startup", DATA_COND, not nstartup, DATA_INT, int(not nstartup),
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "pm2_5_ug_m3", "PM2.5 Mass Concentration", DATA_COND, not pm_2_5_init, DATA_INT, pm_2_5,
            "pm10_0_ug_m3", "PM10 Mass Concentraton", DATA_COND, not pm_10_init, DATA_INT, pm_10,
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1

    elif s_type == SENSOR_TYPE_CO2:
        co2 = (((msg[4] & 0xf0) >> 4) * 1000 + (msg[4] & 0x0f) * 100 + ((msg[5] & 0xf0) >> 4) * 10
               + (msg[5] & 0x0f))
        co2_init = (msg[5] & 0x0f) == 0x0f

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Bresser-CO2",
            "id", "", DATA_INT, id_,
            "channel", "", DATA_INT, chan,
            "startup", "Startup", DATA_COND, not nstartup, DATA_INT, int(not nstartup),
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "co2_ppm", "Carbon Dioxide", DATA_COND, not co2_init, DATA_FORMAT, "%d ppm", DATA_INT, co2,
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1

    elif s_type == SENSOR_TYPE_HCHO_VOC:
        hcho = (((msg[4] & 0xf0) >> 4) * 1000 + (msg[4] & 0x0f) * 100 + ((msg[5] & 0xf0) >> 4) * 10
                + (msg[5] & 0x0f))
        voc = msg[22] & 0x0f
        hcho_init = (msg[5] & 0x0f) == 0x0f
        voc_init = voc == 0x0f

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Bresser-HCHOVOC",
            "id", "", DATA_INT, id_,
            "channel", "", DATA_INT, chan,
            "startup", "Startup", DATA_COND, not nstartup, DATA_INT, int(not nstartup),
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "hcho_ppb", "Formaldehyde", DATA_COND, not hcho_init, DATA_FORMAT, "%d ppb", DATA_INT, hcho,
            "voc_level", "Volatile Organic Compounds", DATA_COND, not voc_init, DATA_FORMAT, "%d", DATA_INT, voc,
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1

    decoder.logf(2, "bresser_7in1_decode", "DECODE_FAIL_SANITY, s_type=%d not implemented", s_type)
    return DECODE_FAIL_SANITY
