"""Schrader Motorcycle TPMS sensor.

Ported from rtl_433 src/devices/tpms_schrader_motorcycle.c (GPL-2.0-or-later), Copyright (C) 2026 Bruno OCTAU (ProfBoc75).

OOK Manchester zero-bit; 13 bit preamble 0x7ff8 followed by 7 bytes with CRC-8 (poly 0x07, init 0xe0).
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="tpms_schrader_motorcycle", name="Schrader Motorcycle TPMS sensor", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=122, long_width=122, reset_limit=375,
        fields=["model", "type", "id", "pressure_kPa", "temperature_C", "mic"])
def tpms_schrader_motorcycle_decode(decoder, bitbuffer):
    b = bytearray(7)
    # preamble off 13 bit
    preamble_pattern = b"\x7f\xf8"

    if bitbuffer.num_rows != 1:
        decoder.logf(2, "tpms_schrader_motorcycle_decode", "Row error")
        return DECODE_ABORT_EARLY

    len_ = bitbuffer.bits_per_row[0]
    pos = bitbuffer.search(0, 0, preamble_pattern, 13)  # preamble based on 13 bit
    if pos >= len_:
        decoder.logf(2, "tpms_schrader_motorcycle_decode", "Preamble not found")
        return DECODE_ABORT_EARLY

    pos += 13
    if len_ - pos < 56:
        decoder.logf(2, "tpms_schrader_motorcycle_decode", "Too short")
        return DECODE_ABORT_LENGTH

    bitbuffer.extract_bytes(0, pos, b, 7 * 8)
    decoder.log_bitrow(2, "tpms_schrader_motorcycle_decode", b, 56, "MSG")

    if crc8(b, 7, 0x07, 0xe0):
        decoder.logf(2, "tpms_schrader_motorcycle_decode", "CRC error")
        return DECODE_FAIL_MIC  # crc mismatch

    id_ = ((b[0] & 0x03) << 22) | (b[1] << 14) | (b[2] << 6) | (b[3] >> 2)
    pressure_raw = ((b[3] & 0x03) << 8) | b[4]
    pressure_kpa = f32(pressure_raw * f32(0.5))
    temperature_c = float(b[5] - 50)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Schrader-Motorcycle",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_FORMAT, "%u", DATA_INT, id_,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, pressure_kpa,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature_c,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
