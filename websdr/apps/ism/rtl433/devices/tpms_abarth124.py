"""VDO TPMS Type TG1C (Abarth 124 Spider) and Shenzhen EGQ Q85 TPMS.

Ported from rtl_433 src/devices/tpms_abarth124.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Data layout (bytes): TG1C II II II II ?? PP TT SS CC; Q85 adds FF CR CR (0x40, CRC-16 CCITT-FALSE little-endian).
"""
from ..bit_util import crc16, f32, xor_bytes
from ..bitbuffer import BitBuffer
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

MODEL_TG1C = 1
MODEL_Q85 = 2


def tpms_abarth124_decode(decoder, bitbuffer, row, bitpos, type_):
    packet_bits = BitBuffer()

    # 9 byte or 12 byte
    if type_ == MODEL_TG1C:
        data_len = 72
    elif type_ == MODEL_Q85:
        data_len = 96
    else:
        decoder.log(2, "tpms_abarth124_decode", "Unknown model")
        return 0

    bitbuffer.manchester_decode(row, bitpos, packet_bits, data_len)

    # make sure we decoded the expected number of bits
    if packet_bits.bits_per_row[0] < data_len:
        decoder.log(2, "tpms_abarth124_decode", "Packet too short")
        return 0

    b = packet_bits.bb[0]

    # check checksum (checksum8 xor) same for both type model
    checksum = xor_bytes(b, 9)
    if checksum != 0:
        decoder.log(2, "tpms_abarth124_decode", "Checksum failed")
        return 0

    press_raw = b[5]
    temp_raw = b[6]
    status = b[7]
    flags = "%02x" % b[4]
    id_str = "%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3])

    # Plausibility bound on temperature using the documented working ranges (TG1C: -50 to 125 C; Q85: -20 to 80 C)
    temp_c_check = float(temp_raw) - 50.0 if type_ == MODEL_TG1C else float(temp_raw) - 55.0
    temp_min = -50.0 if type_ == MODEL_TG1C else -20.0
    temp_max = 125.0 if type_ == MODEL_TG1C else 80.0
    if temp_c_check < temp_min or temp_c_check > temp_max:
        decoder.logf(2, "tpms_abarth124_decode", "implausible temperature: %.0f C", temp_c_check)
        return 0

    if type_ == MODEL_Q85:
        # check CRC for 0 to 9 byte only if type Q85, CRC 16 CCITT-FALSE little-endian
        crc_little_endian = (b[11] << 8) | b[10]
        crc_result = crc16(b, 10, 0x1021, 0xffff)  # CRC-16 CCITT-FALSE
        if crc_result != crc_little_endian:
            decoder.log(2, "tpms_abarth124_decode", "CRC Failed")
            return 0

    decoder.output_data(data_make(
        "model", "", DATA_COND, type_ == MODEL_TG1C, DATA_STRING, "Abarth-124Spider",
        "model", "", DATA_COND, type_ == MODEL_Q85, DATA_STRING, "Shenzhen-EGQQ85",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "flags", "", DATA_STRING, flags,
        "pressure_kPa", "Pressure", DATA_COND, type_ == MODEL_TG1C, DATA_FORMAT, "%.0f kPa", DATA_DOUBLE,
        float(press_raw) * 1.38,
        "pressure_kPa", "Pressure", DATA_COND, type_ == MODEL_Q85, DATA_FORMAT, "%.0f kPa", DATA_DOUBLE,
        float(press_raw) * 3,
        "temperature_C", "Temperature", DATA_COND, type_ == MODEL_TG1C, DATA_FORMAT, "%.0f C", DATA_DOUBLE,
        float(temp_raw) - 50.0,
        "temperature_C", "Temperature", DATA_COND, type_ == MODEL_Q85, DATA_FORMAT, "%.0f C", DATA_DOUBLE,
        float(temp_raw) - 55.0,
        "status", "", DATA_INT, status,
        "mic", "Integrity", DATA_COND, type_ == MODEL_TG1C, DATA_STRING, "CHECKSUM",
        "mic", "Integrity", DATA_COND, type_ == MODEL_Q85, DATA_STRING, "CRC"))
    return 1


@device(key="tpms_abarth124", name="Abarth 124 Spider and Shenzhen EGQ Q85 TPMS", modulation=FSK_PULSE_PCM,
        short_width=52, long_width=52, reset_limit=150,
        fields=["model", "type", "id", "flags", "pressure_kPa", "temperature_C", "status", "code", "mic"])
def tpms_abarth124_callback(decoder, bitbuffer):
    # preamble
    preamble_pattern = bytes([0xaa, 0xaa, 0xa9])  # after invert

    events = 0

    bitbuffer.invert()
    bits = bitbuffer.bits_per_row[0]

    # Define the type model, around 195 bits for TG1C MC encoded (72 bits), around 353 bits for Q85 (96 bits)
    if 150 < bits < 210:
        type_ = MODEL_TG1C
    elif 210 < bits < 400:
        type_ = MODEL_Q85
    else:
        decoder.log(2, "tpms_abarth124_callback", "Length does not match")
        return DECODE_ABORT_LENGTH

    # Find a preamble with enough bits after it that it could be a complete packet
    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 24)
        if bitpos + 80 > bitbuffer.bits_per_row[0]:
            break
        events += tpms_abarth124_decode(decoder, bitbuffer, 0, bitpos + 24, type_)
        bitpos += 2

    return events
