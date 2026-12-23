"""Fine Offset WH1050 and TFA 30.3151 Weather Station.

Ported from rtl_433 src/devices/fineoffset_wh1050.c (GPL-2.0-or-later), Copyright (C) 2016 Nicola Quiriti ('ovrheat'),
modifications 2016 by Don More, 2023 Bruno OCTAU (ProfBoc75) for TFA 30.3151 FSK.

Weather data (msg_type 5) and time data (msg_type 6), preamble 0xFF (OOK) or 0xAAAAAA2DD4 (FSK), 72 bit payload with
CRC-8 (poly 0x31, init 0x00).
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, FSK_PULSE_PCM, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

TYPE_OOK = 1
TYPE_FSK = 2

_FIELDS = ["model", "id", "msg_type", "battery_ok", "temperature_C", "humidity", "wind_avg_km_h", "wind_max_km_h",
           "rain_mm", "radio_clock", "mic"]


def fineoffset_wh1050_decode(decoder, bitbuffer, bitpos, type_):
    fn = "fineoffset_wh1050_decode"
    br = bytearray(9)

    bitbuffer.extract_bytes(0, bitpos, br, 9 * 8)

    if crc8(br, 9, 0x31, 0x00):
        return 0  # DECODE_FAIL_MIC

    # GETTING MESSAGE TYPE
    msg_type = br[0] >> 4

    if msg_type == 5:
        # GETTING WEATHER SENSORS DATA
        temp_sign = (br[1] & 0x08) >> 3  # only FSK version
        temp_raw = ((br[1] & 0x03) << 8) | br[2]
        rain_raw = (br[6] << 8) | br[7]
        if type_ == TYPE_OOK:
            temperature = f32((temp_raw - 400) * f32(0.1))
            rain = f32(rain_raw * f32(0.3))
        else:
            temperature = f32(temp_raw * f32(0.1))
            rain = f32(rain_raw * f32(0.5))
            if temp_sign:
                temperature = -temperature
        humidity = br[3]
        speed = f32(f32(br[4] * f32(0.34)) * f32(3.6))  # m/s -> km/h
        gust = f32(f32(br[5] * f32(0.34)) * f32(3.6))  # m/s -> km/h
        device_id = (br[0] << 4 & 0xf0) | (br[1] >> 4)
        battery_low = br[1] & 0x04

        data = data_make(
            "model", "", DATA_COND, type_ == TYPE_OOK, DATA_STRING, "Fineoffset-WH1050",
            "model", "", DATA_COND, type_ == TYPE_FSK, DATA_STRING, "TFA-303151",
            "id", "Station ID", DATA_FORMAT, "%02X", DATA_INT, device_id,
            "msg_type", "Msg type", DATA_INT, msg_type,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "wind_avg_km_h", "Wind avg speed", DATA_FORMAT, "%.2f km/h", DATA_DOUBLE, speed,
            "wind_max_km_h", "Wind gust", DATA_FORMAT, "%.2f km/h ", DATA_DOUBLE, gust,
            "rain_mm", "Total rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain,
            "mic", "Integrity", DATA_STRING, "CRC")
    elif msg_type == 6:
        # GETTING TIME DATA
        device_id = (br[0] << 4 & 0xf0) | (br[1] >> 4)
        battery_low = br[1] & 0x04
        hours = ((br[2] & 0x30) >> 4) * 10 + (br[2] & 0x0F)
        minutes = ((br[3] & 0xF0) >> 4) * 10 + (br[3] & 0x0F)
        seconds = ((br[4] & 0xF0) >> 4) * 10 + (br[4] & 0x0F)
        year = ((br[5] & 0xF0) >> 4) * 10 + (br[5] & 0x0F) + 2000
        month = ((br[6] & 0x10) >> 4) * 10 + (br[6] & 0x0F)
        day = ((br[7] & 0xF0) >> 4) * 10 + (br[7] & 0x0F)

        clock_str = "%04d-%02d-%02dT%02d:%02d:%02d" % (year, month, day, hours, minutes, seconds)

        data = data_make(
            "model", "", DATA_COND, type_ == TYPE_OOK, DATA_STRING, "Fineoffset-WH1050",
            "model", "", DATA_COND, type_ == TYPE_FSK, DATA_STRING, "TFA-303151",
            "id", "Station ID", DATA_FORMAT, "%02X", DATA_INT, device_id,
            "msg_type", "Msg type", DATA_INT, msg_type,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "radio_clock", "Radio Clock", DATA_STRING, clock_str,
            "mic", "Integrity", DATA_STRING, "CRC")
    else:
        decoder.logf(1, fn, "Unknown msg type %x", msg_type)
        return 0  # DECODE_FAIL_MIC

    decoder.output_data(data)
    return 1


@device(key="fineoffset_wh1050", name="Fine Offset WH1050 Weather Station", modulation=OOK_PULSE_PWM, short_width=544,
        long_width=1524, reset_limit=10520, fields=_FIELDS)
@device(key="tfa_303151", name="TFA 30.3151 Weather Station", modulation=FSK_PULSE_PCM, short_width=60, long_width=60,
        reset_limit=2500, priority=10,  # Eliminate false positives by letting Fineoffset/Ecowitt WH55 go earlier
        fields=_FIELDS)
def fineoffset_wh1050_callback(decoder, bitbuffer):
    """Fineoffset or TFA OOK/FSK protocol."""
    bitpos = 0
    events = 0

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    # The normal preamble for WH1050 is 8 1s (0xFF) followed by 4 0s for a total 80 bit message.
    # Digitech XC0346 (and possibly other models) only sends 7 1 bits (0xFE), for a total 79 bit message.
    # In both cases, we extract the 72 bits after the preamble.
    # For FSK version TFA 30.3151 the preamble is aaaaaa2dd4 and the message payload is repeated 6 times
    # (gap, preamble, message, gap, ...) in one row of 754 bits; the preamble is searched in a loop.
    bits = bitbuffer.bits_per_row[0]
    preamble_byte = bitbuffer.bb[0][0]  # for OOK
    preamble_fsk = bytes([0xAA, 0x2D, 0xD4])  # part of preamble and sync word for FSK
    if bits == 79 and preamble_byte == 0xfe:
        fineoffset_wh1050_decode(decoder, bitbuffer, 7, TYPE_OOK)
    elif bits == 80 and preamble_byte == 0xff:
        fineoffset_wh1050_decode(decoder, bitbuffer, 8, TYPE_OOK)
    elif 112 < bits < 1000:
        while True:
            bitpos = bitbuffer.search(0, bitpos, preamble_fsk, len(preamble_fsk) * 8)
            if bitpos + 72 > bitbuffer.bits_per_row[0]:
                break
            events += fineoffset_wh1050_decode(decoder, bitbuffer, bitpos + len(preamble_fsk) * 8, TYPE_FSK)
            bitpos += 123
    else:
        return DECODE_ABORT_LENGTH
    return events
