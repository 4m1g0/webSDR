"""Fine Offset WH1080/WH3080 Weather Station (OOK PWM and FSK variants).

Ported from rtl_433 src/devices/fineoffset_wh1080.c (GPL-2.0-or-later), Copyright (C) 2016-2017 Nicola Quiriti
('ovrheat' - 'seven'), based on Stanislaw Pitucha's code stub for the Digitech XC0348.

Data layout: ``ff FI IT TT HH SS GG ?R RR BD CC``; msg_type 0 = weather, 1 = datetime, 2 = WH3080 UV/light.
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_WIND_DIR_DEGR = (0, 23, 45, 68, 90, 113, 135, 158, 180, 203, 225, 248, 270, 293, 315, 338)

# The transmission differences are 8 preamble bits (EPB) and 7 preamble bits (SPB)
EPB = 8
SPB = 7

TYPE_OOK = 1
TYPE_FSK = 2

_FIELDS = ["model", "subtype", "id", "battery_ok", "temperature_C", "humidity", "wind_dir_deg", "wind_avg_km_h",
           "wind_max_km_h", "rain_mm", "signal", "radio_clock", "sensor_code", "uv_sensor_id", "uv_status", "uv_index",
           "lux", "wm", "mic"]


def fineoffset_wh1080_callback(decoder, bitbuffer, type_):
    fn = "fineoffset_wh1080_callback"
    sens_msg = 10  # 10=Weather/Time sensor  7=UV/Light sensor
    bbuf = bytearray(11)  # max 8 / 11 bytes needed
    fsk_preamble = bytes([0xAA, 0x2D, 0xD4])

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    if type_ == TYPE_FSK:
        bit_offset = bitbuffer.search(0, 0, fsk_preamble, len(fsk_preamble) * 8) + len(fsk_preamble) * 8
        if bit_offset + len(bbuf) * 8 > bitbuffer.bits_per_row[0]:  # Did not find a big enough package
            decoder.log_bitbuffer(1, fn, bitbuffer, "short package. Header index: %u" % bit_offset)
            return DECODE_ABORT_LENGTH
        bitbuffer.extract_bytes(0, bit_offset - 8, bbuf, len(bbuf) * 8)
        br = bbuf
        br[0] = 0xFF  # Emulate OOK payload
        preamble = EPB
    elif 88 <= bitbuffer.bits_per_row[0] < 100:  # FineOffset WH1080/3080 Weather data msg
        preamble = EPB
        sens_msg = 10
        br = bitbuffer.bb[0]
    elif bitbuffer.bits_per_row[0] == 87:  # FineOffset WH1080/3080 Weather data msg (different version (newest?))
        preamble = SPB
        sens_msg = 10
        # 7 bits of preamble, bit shift the whole buffer and fix the bytestream
        bitbuffer.extract_bytes(0, 7, memoryview(bbuf)[1:], 10 * 8)
        bbuf[0] = (bitbuffer.bb[0][0] >> 1) | 0x80
        br = bbuf
    elif bitbuffer.bits_per_row[0] == 64:  # FineOffset WH3080 UV/Light data msg
        preamble = EPB
        sens_msg = 7
        br = bitbuffer.bb[0]
    elif bitbuffer.bits_per_row[0] == 63:  # FineOffset WH3080 UV/Light data msg (different version (newest?))
        preamble = SPB
        sens_msg = 7
        # 7 bits of preamble, bit shift the whole buffer and fix the bytestream
        bitbuffer.extract_bytes(0, 7, memoryview(bbuf)[1:], 7 * 8)
        bbuf[0] = (bitbuffer.bb[0][0] >> 1) | 0x80
        br = bbuf
    else:
        return DECODE_ABORT_LENGTH

    decoder.log_bitrow(1, fn, br, sens_msg * 8, "Fine Offset WH1080 data ")

    if br[0] != 0xff:
        return DECODE_FAIL_SANITY  # preamble missing

    if sens_msg == 10:
        if crc8(br, 11, 0x31, 0xff):  # init is 0 if we skip the preamble
            return DECODE_FAIL_MIC  # crc mismatch
    else:
        if crc8(br, 8, 0x31, 0xff):  # init is 0 if we skip the preamble
            return DECODE_FAIL_MIC  # crc mismatch

    if (br[1] >> 4) == 0x0a:
        msg_type = 0  # WH1080/3080 Weather msg
    elif (br[1] >> 4) == 0x0b:
        msg_type = 1  # WH1080/3080 Datetime msg
    elif (br[1] >> 4) == 0x07:
        msg_type = 2  # WH3080 UV/Light msg
    else:
        # 0x03 is WH0530, Alecto WS-1200
        # 0x05 is Alecto WS-1200 DCF77
        return DECODE_FAIL_SANITY

    # GETTING WEATHER SENSORS DATA
    if type_ == TYPE_OOK:
        temp_raw = ((br[2] & 0x03) << 8) | br[3]  # only 10 bits, discard top bits
        temperature = f32((temp_raw - 400) * f32(0.1))
    else:
        temp_raw = ((br[2] & 0x0F) << 8) | br[3]
        if temp_raw & 0x800:
            temp_raw &= 0x7FF  # remove sign bit
            temp_raw = -temp_raw  # reverse magnitude
        temperature = f32(temp_raw * f32(0.1))
    humidity = br[4]
    direction_deg = _WIND_DIR_DEGR[br[9] & 0x0f]
    speed = f32(f32(br[5] * f32(0.34)) * f32(3.6))  # m/s -> km/h
    gust = f32(f32(br[6] * f32(0.34)) * f32(3.6))  # m/s -> km/h
    rain_raw = ((br[7] & 0x0f) << 8) | br[8]
    rain = f32(rain_raw * f32(0.3))
    device_id = (br[1] << 4 & 0xf0) | (br[2] >> 4)
    battery_low = (br[9] >> 4) == 1

    # GETTING UV DATA
    uv_sensor_id = (br[1] << 4 & 0xf0) | (br[2] >> 4)
    uv_status_ok = br[3] == 85
    uv_index = br[2] & 0x0F

    # GETTING LIGHT DATA
    light = (br[4] << 16) | (br[5] << 8) | br[6]
    lux = light * 0.1
    if preamble == SPB:
        wm = f32(f32(light) / f32(1265.8))
    else:  # EPB
        wm = f32(f32(light) / f32(6830.0))

    # GETTING TIME DATA
    signal_type = (br[2] & 0x0F) == 10
    signal_type_str = "DCF77" if signal_type else "WWVB/MSF"

    hours = ((br[3] & 0x30) >> 4) * 10 + (br[3] & 0x0F)
    minutes = ((br[4] & 0xF0) >> 4) * 10 + (br[4] & 0x0F)
    seconds = ((br[5] & 0xF0) >> 4) * 10 + (br[5] & 0x0F)
    year = ((br[6] & 0xF0) >> 4) * 10 + (br[6] & 0x0F) + 2000
    month = ((br[7] & 0x10) >> 4) * 10 + (br[7] & 0x0F)
    day = ((br[8] & 0xF0) >> 4) * 10 + (br[8] & 0x0F)

    # PRESENTING DATA
    if msg_type == 0:
        data = data_make(
            "model", "", DATA_STRING, "Fineoffset-WHx080",
            "subtype", "Msg type", DATA_INT, msg_type,
            "id", "Station ID", DATA_INT, device_id,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "wind_dir_deg", "Wind Direction", DATA_INT, direction_deg,
            "wind_avg_km_h", "Wind avg speed", DATA_FORMAT, "%.2f km/h", DATA_DOUBLE, speed,
            "wind_max_km_h", "Wind gust", DATA_FORMAT, "%.2f km/h", DATA_DOUBLE, gust,
            "rain_mm", "Total rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain,
            "mic", "Integrity", DATA_STRING, "CRC")
    elif msg_type == 1:
        clock_str = "%04d-%02d-%02dT%02d:%02d:%02d" % (year, month, day, hours, minutes, seconds)
        data = data_make(
            "model", "", DATA_STRING, "Fineoffset-WHx080",
            "subtype", "Msg type", DATA_INT, msg_type,
            "id", "Station ID", DATA_INT, device_id,
            "signal", "Signal Type", DATA_STRING, signal_type_str,
            "radio_clock", "Radio Clock", DATA_STRING, clock_str,
            "mic", "Integrity", DATA_STRING, "CRC")
    else:
        data = data_make(
            "model", "", DATA_STRING, "Fineoffset-WHx080",
            "subtype", "Msg type", DATA_INT, msg_type,
            "uv_sensor_id", "UV Sensor ID", DATA_INT, uv_sensor_id,
            "uv_status", "Sensor Status", DATA_STRING, "OK" if uv_status_ok else "ERROR",
            "uv_index", "UV Index", DATA_INT, uv_index,
            "lux", "Lux", DATA_FORMAT, "%.1f", DATA_DOUBLE, lux,
            "wm", "Watts/m", DATA_FORMAT, "%.2f", DATA_DOUBLE, wm,
            "mic", "Integrity", DATA_STRING, "CRC")
    decoder.output_data(data)
    return 1


@device(key="fineoffset_wh1080", name="Fine Offset Electronics WH1080/WH3080 Weather Station",
        modulation=OOK_PULSE_PWM, short_width=544, long_width=1524, reset_limit=2800, fields=_FIELDS)
def fineoffset_wh1080_callback_ook(decoder, bitbuffer):
    return fineoffset_wh1080_callback(decoder, bitbuffer, TYPE_OOK)


@device(key="fineoffset_wh1080_fsk", name="Fine Offset Electronics WH1080/WH3080 Weather Station (FSK)",
        modulation=FSK_PULSE_PCM, short_width=58, long_width=58, reset_limit=5800, fields=_FIELDS)
def fineoffset_wh1080_callback_fsk(decoder, bitbuffer):
    return fineoffset_wh1080_callback(decoder, bitbuffer, TYPE_FSK)
