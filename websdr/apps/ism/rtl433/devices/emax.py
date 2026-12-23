"""Emax W6 Professional Weather Station and rebrands (Altronics X7063/4/A, Optex 990040, ... LaCrosse WS6262).

Ported from rtl_433 src/devices/emax.c (GPL-2.0-or-later), Copyright (C) 2022 Christian W. Zuckschwerdt,
based on protocol decoding by Thomas White (Altronics X7064 first, then Optex 990040 / Emax W6 by Profboc75).

FSK PCM, 32 byte message after the preamble ffffaaaaaaaaaacaca54 (33 bytes for the rain/wind station).
Temp/Hum sensor: AA MC II IF AT TA AT HH AA ... SS; weather station: AA KC II IF 0T TT HH 0W WW 0D DD RR RR ...
"""
from ..bit_util import add_bytes, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

EMAX_MESSAGE_BITLEN = 264  # 33 * 8

_NAME = ("Emax W6, rebrand Altronics x7063/4/x7064A, Optex 990040/50/51, Orium 13093/13123, Infactory FWS-1200, "
         "Newentor Q9, Otio 810025, Protmex PT3390A, Jula Marquant 014331/32, TechniSat IMETEO X6 76-4924-00, "
         "Weather Station or temperature/humidity sensor")


@device(key="emax", name=_NAME, modulation=FSK_PULSE_PCM, short_width=90, long_width=90, reset_limit=9000,
        fields=["model", "id", "channel", "battery_ok", "temperature_F", "temperature_C", "humidity",
                "wind_avg_km_h", "wind_max_km_h", "rain_mm", "wind_dir_deg", "uvi", "light_lux", "pairing", "mic"])
def emax_decode(decoder, bitbuffer):
    # full preamble is ffffaaaaaaaaaacaca54
    preamble_pattern = bytes([0xaa, 0xaa, 0xca, 0xca, 0x54])

    # Because of a gap false positive if LUX at max for weather station, only single row to be analyzed
    # with expected 3 repeats inside the data.
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    ret = 0
    pos = 0
    while True:
        pos = bitbuffer.search(0, pos, preamble_pattern, len(preamble_pattern) * 8)
        if pos + EMAX_MESSAGE_BITLEN > bitbuffer.bits_per_row[0]:
            break
        if pos >= bitbuffer.bits_per_row[0]:
            decoder.log(2, "emax_decode", "Preamble not found")
            ret = DECODE_ABORT_EARLY
            continue

        decoder.logf(2, "emax_decode", "Found Emax preamble pos: %d", pos)
        pos += len(preamble_pattern) * 8

        # we expect at least 32 bytes
        if pos + 32 * 8 > bitbuffer.bits_per_row[0]:
            decoder.log(2, "emax_decode", "Length check fail")
            ret = DECODE_ABORT_LENGTH
            continue

        b = bytearray(32)
        bitbuffer.extract_bytes(0, pos, b, len(b) * 8)

        kind = (b[1] & 0xf0) >> 4
        subtype = b[3] & 0x03

        # verify checksum, 2 formulas, depends on the subtype model
        checksum = add_bytes(b, 31)
        if kind != 0 and subtype == 0x3:  # same formula but 0x9A offset for Altronics-X7064A model only
            checksum -= 0x9A
        if (checksum & 0xff) != b[31]:
            decoder.log(2, "emax_decode", "Checksum fail")
            ret = DECODE_FAIL_MIC
            continue

        channel = b[1] & 0x0f
        id_ = (b[2] << 4) | (b[3] >> 4)
        battery_low = b[3] & 0x08
        pairing = b[3] & 0x04

        # depend if external temp/hum sensor or Weather rain/wind station the values are not decode the same
        temp_f = 0.0
        temp_c = 0.0
        if kind != 0:  # if not Rain/Wind ... sensor
            temp_raw = ((b[4] & 0x0f) << 8) | (b[5] & 0xf0) | (b[6] & 0x0f)  # weird format
            if subtype == 0x1:
                temp_f = f32((temp_raw - 900) * f32(0.1))
            if subtype == 0x3:
                temp_c = f32((temp_raw - 500) * f32(0.1))
            humidity = b[7]

            data = data_make(
                "model", "", DATA_COND, subtype == 0x1, DATA_STRING, "Altronics-X7064",
                "model", "", DATA_COND, subtype == 0x3, DATA_STRING, "Altronics-X7064A",
                "id", "", DATA_FORMAT, "%03x", DATA_INT, id_,
                "channel", "Channel", DATA_INT, channel,
                "battery_ok", "Battery_OK", DATA_INT, int(not battery_low),
                "temperature_F", "Temperature", DATA_COND, subtype == 0x1, DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp_f,
                "temperature_C", "Temperature", DATA_COND, subtype == 0x3, DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
                "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
                "pairing", "Pairing", DATA_COND, pairing, DATA_INT, int(bool(pairing)),
                "mic", "Integrity", DATA_STRING, "CHECKSUM",
                None)
            decoder.output_data(data)
            return 1
        else:  # if Rain/Wind sensor
            temp_raw = ((b[4] & 0x0f) << 8) | b[5]  # weird format
            temp_f = f32((temp_raw - 900) * f32(0.1))
            humidity = b[6]
            # need to remove 1 from byte, 0x01 - 1 = 0, 0x02 - 1 = 1 ... 0xff - 1 = 254, 0x00 - 1 = 255.
            wind_raw = (((b[7] - 1) & 0xff) << 8) | ((b[8] - 1) & 0xff)
            speed_kmh = f32(wind_raw * f32(0.2))
            direction_deg = (((b[9] - 1) & 0x0f) << 8) | ((b[10] - 1) & 0xff)
            rain_raw = (((b[11] - 1) & 0xff) << 8) | ((b[12] - 1) & 0xff)
            rain_mm = f32(rain_raw * f32(0.2))

            if b[29] == 0x17:  # with UV/Lux, without Wind Gust
                uv_index = (b[13] - 1) & 0x1f
                lux_14 = (b[14] - 1) & 0xFF
                lux_15 = (b[15] - 1) & 0xFF
                lux_multi = (lux_14 & 0x80) >> 7
                light_lux = ((lux_14 & 0x7f) << 8) | lux_15
                if lux_multi == 1:
                    light_lux = light_lux * 10
                tag = ((b[13] - 1) & 0xC0) >> 6  # if tag = 3 = model IMETEO X6 without UV and LUX #2753

                data = data_make(
                    "model", "", DATA_COND, tag != 3, DATA_STRING, "Emax-W6",
                    "model", "", DATA_COND, tag == 3, DATA_STRING, "IMETEO-X6",
                    "id", "", DATA_FORMAT, "%03x", DATA_INT, id_,
                    "channel", "Channel", DATA_INT, channel,
                    "battery_ok", "Battery_OK", DATA_INT, int(not battery_low),
                    "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp_f,
                    "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
                    "wind_avg_km_h", "Wind avg speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed_kmh,
                    "wind_dir_deg", "Wind Direction", DATA_INT, direction_deg,
                    "rain_mm", "Total rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
                    "uvi", "UV Index", DATA_COND, tag != 3, DATA_FORMAT, "%.0f", DATA_DOUBLE, float(uv_index),
                    "light_lux", "Lux", DATA_COND, tag != 3, DATA_FORMAT, "%u", DATA_INT, light_lux,
                    "pairing", "Pairing?", DATA_COND, pairing, DATA_INT, int(bool(pairing)),
                    "mic", "Integrity", DATA_STRING, "CHECKSUM",
                    None)
                decoder.output_data(data)
                return 1

            if b[29] == 0x16 and b[14] == 0x01 and b[15] == 0x01:  # without UV/Lux with Wind Gust
                gust_kmh = f32(b[16] / f32(1.5))

                data = data_make(
                    "model", "", DATA_STRING, "Emax-EM3551H",
                    "id", "", DATA_FORMAT, "%03x", DATA_INT, id_,
                    "channel", "Channel", DATA_INT, channel,
                    "battery_ok", "Battery_OK", DATA_INT, int(not battery_low),
                    "temperature_F", "Temperature", DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp_f,
                    "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
                    "wind_avg_km_h", "Wind avg speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed_kmh,
                    "wind_max_km_h", "Wind max speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, gust_kmh,
                    "wind_dir_deg", "Wind Direction", DATA_INT, direction_deg,
                    "rain_mm", "Total rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
                    "pairing", "Pairing?", DATA_COND, pairing, DATA_INT, int(bool(pairing)),
                    "mic", "Integrity", DATA_STRING, "CHECKSUM",
                    None)
                decoder.output_data(data)
                return 1

            if b[29] == 0x16:  # with UV/Lux and Wind Gust (LaCrosse WS6262)
                temp_c = f32((temp_raw - 500) * f32(0.1))
                gust_kmh = f32(b[16] / f32(1.5))
                uv_index = (b[13] - 1) & 0x1f
                lux_14 = (b[14] - 1) & 0xff
                lux_15 = (b[15] - 1) & 0xff
                lux_multi = (lux_14 & 0x80) >> 7
                light_lux = ((lux_14 & 0x7f) << 8) | lux_15
                if lux_multi == 1:
                    light_lux = light_lux * 10

                data = data_make(
                    "model", "", DATA_STRING, "Lacrosse-WS6262",
                    "id", "", DATA_FORMAT, "%03x", DATA_INT, id_,
                    "channel", "Channel", DATA_INT, channel,
                    "battery_ok", "Battery_OK", DATA_INT, int(not battery_low),
                    "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
                    "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
                    "wind_avg_km_h", "Wind avg speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, speed_kmh,
                    "wind_max_km_h", "Wind max speed", DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, gust_kmh,
                    "wind_dir_deg", "Wind Direction", DATA_INT, direction_deg,
                    "rain_mm", "Total rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
                    "uvi", "UV Index", DATA_FORMAT, "%.0f", DATA_DOUBLE, float(uv_index),
                    "light_lux", "Lux", DATA_FORMAT, "%u", DATA_INT, light_lux,
                    "pairing", "Pairing?", DATA_COND, pairing, DATA_INT, int(bool(pairing)),
                    "mic", "Integrity", DATA_STRING, "CHECKSUM",
                    None)
                decoder.output_data(data)
                return 1

        pos += EMAX_MESSAGE_BITLEN
    return ret
