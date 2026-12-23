"""Remote Grill Thermometer (RF-T0912, FCC ID TXRFPT0912, 434.052 MHz).

Ported from rtl_433 src/devices/grill_thermometer.c (GPL-2.0-or-later), Copyright (C) 2023 Ethan Halsall.

10 repetitions of the same 24 bit payload: AAAAAAAA AAAAAAAA BBBBBBBB (A: 16 bit temperature in Fahrenheit, big endian;
B: checksum of A).
"""
from ..bit_util import s16
from ..constants import DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="grill_thermometer", name="RF-T0912 Grill Thermometer", modulation=OOK_PULSE_PWM, short_width=252,
        long_width=736, gap_limit=5000, reset_limit=8068, sync_width=980, priority=10,
        fields=["model", "temperature_F", "overload", "mic"])
def grill_thermometer_decode(decoder, bitbuffer):
    temp_f = 0
    overload = 0
    repeats = 0

    bitbuffer.invert()

    # use the most recent "valid" data that repeats more than once
    for row in range(bitbuffer.num_rows):
        row_data = bitbuffer.bb[row]
        checksum = (row_data[0] + row_data[1]) & 0xFF

        if bitbuffer.bits_per_row[row] != 24 or checksum != row_data[2] or checksum == 0:
            continue

        current_value = s16((row_data[0] << 8) | row_data[1])  # uses sign-extend

        if temp_f != current_value:
            temp_f = current_value
            repeats = 0
        else:
            repeats += 1

    if repeats < 1:
        return DECODE_ABORT_EARLY

    if temp_f == -1029:
        overload = 1

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "RF-T0912",
        "temperature_F", "Temperature", DATA_COND, not overload, DATA_FORMAT, "%.0f F", DATA_DOUBLE, float(temp_f),
        "overload", "Overload", DATA_INT, overload,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
