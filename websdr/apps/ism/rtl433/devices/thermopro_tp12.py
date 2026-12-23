"""ThermoPro TP-12 (also TP08/TP20) Thermometer.

Ported from rtl_433 src/devices/thermopro_tp12.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, lfsr_digest8_reflect
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device

BITS_IN_VALID_ROW = 41


@device(key="thermopro_tp12", name="ThermoPro TP08/TP12/TP20 thermometer", modulation=OOK_PULSE_PPM,
        short_width=500, long_width=1500, gap_limit=2000, reset_limit=4000,
        fields=["model", "id", "temperature_1_C", "temperature_2_C", "mic"])
def thermopro_tp12_decode(decoder, bitbuffer):
    # The device transmits 16 rows, let's check for 3 matching.
    # (Really 17 rows, but the last one doesn't match because it's missing a trailing 1.)
    # Update for TP08: same is true but only 2 rows.
    row = bitbuffer.find_repeated_prefix(5 if bitbuffer.num_rows > 5 else 2,
                                         BITS_IN_VALID_ROW - 1)  # allow 1 bit less to also match the last row
    if row < 0:
        return DECODE_ABORT_EARLY

    bytes_ = bitbuffer.bb[row]
    if not bytes_[0] and not bytes_[1] and not bytes_[2] and not bytes_[3]:
        return DECODE_ABORT_EARLY  # reduce false positives

    if bitbuffer.bits_per_row[row] != BITS_IN_VALID_ROW:
        return DECODE_ABORT_LENGTH

    ic = lfsr_digest8_reflect(bytes_, 4, 0x51, 0x04)
    if ic != bytes_[4]:
        return DECODE_FAIL_MIC
    # Note: the device ID changes randomly each time you replace the battery, so we can't early out based on it.
    device_ = bytes_[0]

    temp1_raw = ((bytes_[2] & 0xf0) << 4) | bytes_[1]
    temp2_raw = ((bytes_[2] & 0x0f) << 8) | bytes_[3]

    temp1_c = f32((temp1_raw - 200) * f32(0.1))
    temp2_c = f32((temp2_raw - 200) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Thermopro-TP12",
        "id", "Id", DATA_INT, device_,
        "temperature_1_C", "Temperature 1 (Food)", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp1_c,
        "temperature_2_C", "Temperature 2 (Barbecue)", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp2_c,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
