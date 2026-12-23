"""ThermoPro TP-11 Thermometer.

Ported from rtl_433 src/devices/thermopro_tp11.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, lfsr_digest8_reflect
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="thermopro_tp11", name="Thermopro TP11 Thermometer", modulation=OOK_PULSE_PPM, short_width=500,
        long_width=1500, gap_limit=2000, reset_limit=4000, fields=["model", "id", "temperature_C", "mic"])
def thermopro_tp11_sensor_callback(decoder, bitbuffer):
    # Compare first four bytes of rows that have 32 or 33 bits.
    row = bitbuffer.find_repeated_row(2, 32)
    if row < 0:
        return DECODE_ABORT_EARLY
    b = bitbuffer.bb[row]

    if bitbuffer.bits_per_row[row] > 33:
        return DECODE_ABORT_LENGTH

    ic = lfsr_digest8_reflect(b, 3, 0x51, 0x04)
    if ic != b[3]:
        return DECODE_FAIL_MIC

    # No need to decode/extract values for simple test
    if (not b[0] and not b[1] and not b[2] and not b[3]) or (b[0] == 0xff and b[1] == 0xff and b[2] == 0xff
                                                              and b[3] == 0xff):
        decoder.log(2, "thermopro_tp11_sensor_callback", "DECODE_FAIL_SANITY data all 0x00 or 0xFF")
        return DECODE_FAIL_SANITY

    device_ = (b[0] << 4) | (b[1] >> 4)
    temp_raw = ((b[1] & 0x0f) << 8) | b[2]
    temp_c = f32((temp_raw - 200) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Thermopro-TP11",
        "id", "Id", DATA_INT, device_,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
