"""Lidl Auriol 4-LD5661/4-LD5972/4-LD6313 and Aldi Sempre 4-AH0423-4 temperature/rain sensors.

Ported from rtl_433 src/devices/auriol_4ld5661.c (GPL-2.0-or-later), Copyright (C) 2021 Balazs H., Copyright (C) 2023
Peter Soos, Copyright (C) 2023 Gerald Reisinger.

Data layout: ``IIIIIIII B?CCTTTT TTTTTTTT FFFFRRRR RRRRRRRR RRRRRRRR RRRR`` (id, battery, flag, channel, 12 bit signed
temperature x10, 0xf separator, 24 bit rain tip counter).
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="auriol_4ld5661", name="Auriol 4-LD5661/4-LD5972/4-LD6313, Sempre 4-AH0423-4 temperature/rain sensors",
        modulation=OOK_PULSE_PPM, short_width=1000, long_width=2000, sync_width=2500, gap_limit=2500,
        reset_limit=4000, disabled=1,  # no sync-word, no fix id, no checksum
        fields=["model", "id", "battery_ok", "temperature_C", "rain_mm", "rain"])
def auriol_4ld5661_decode(decoder, bitbuffer):
    ret = 0
    for i in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[i] != 52:
            ret = DECODE_ABORT_LENGTH
            continue
        b = bitbuffer.bb[i]
        id_ = b[0]
        batt_ok = b[1] >> 7
        if b[3] != 0xf0 or (b[1] & 0x40) != 0:
            ret = DECODE_FAIL_MIC
            continue

        temp_raw = s16(((b[1] & 0x0f) << 12) | (b[2] << 4))  # uses sign extend
        temp_c = f32((temp_raw >> 4) * f32(0.1))
        rain_raw = (b[4] << 12) | (b[5] << 4) | b[6] >> 4
        # the gauge's tip is about 1 mm of rain, so the (inaccurate) 0.3 mm multiplier of the display unit is corrected
        rain = f32(rain_raw * f32(1.0))

        decoder.output_data(data_make(
            "model", "Model", DATA_STRING, "Auriol-4LD5661",
            "id", "ID", DATA_FORMAT, "%02x", DATA_INT, id_,
            "battery_ok", "Battery OK", DATA_INT, batt_ok,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
            "rain_mm", "Rain", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain,
            "rain", "Rain tips", DATA_INT, rain_raw))
        return 1
    return ret
