"""WG-PB12V1 Temperature Sensor.

Ported from rtl_433 src/devices/wg_pb12v1.c (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark,
Modifications Copyright (C) 2017 Ciarán Mooney.
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_OTHER, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="wg_pb12v1", name="WG-PB12V1 Temperature Sensor", modulation=OOK_PULSE_PWM, short_width=564,
        long_width=1476, reset_limit=2500, fields=["model", "id", "temperature_C", "mic"])
def wg_pb12v1_decode(decoder, bitbuffer):
    b = bitbuffer.bb[0]
    if bitbuffer.bits_per_row[0] < 48:
        return DECODE_ABORT_LENGTH
    if b[0] != 0xFF:
        return DECODE_ABORT_EARLY
    if (b[1] & 0xf0) != 0x30:
        return DECODE_ABORT_EARLY
    if b[5] != crc8(b[1:], 4, 0x31, 0):
        return DECODE_FAIL_MIC
    if b[4] != 0xFF:
        return DECODE_FAIL_OTHER

    id_ = b[3] & 0x1F
    temp_raw = ((b[1] & 0x0F) << 8) | b[2]
    temp_c = f32((temp_raw - 400) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "WG-PB12V1",
        "id", "ID", DATA_INT, id_,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
