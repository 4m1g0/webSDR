"""Burnhard BBQ thermometer.

Ported from rtl_433 src/devices/burnhardbbq.c (GPL-2.0-or-later), Copyright (C) 2021 Christian Fetzer.

Data format: 1f 22 00 9052 44 1425e5 1e 8  (AA SD ?? TTTT mt XXYXYY CC ?).
"""
from ..bit_util import f32, lfsr_digest8_reflect
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_MEAT = {0: "free", 1: "beef", 2: "veal", 3: "pork", 4: "chicken", 5: "lamb", 6: "fish", 7: "ham"}
_TASTE = {0: "rare", 1: "medium rare", 2: "medium", 3: "medium well", 4: "well done"}


@device(key="burnhardbbq", name="Burnhard BBQ thermometer", modulation=OOK_PULSE_PWM, short_width=240,
        long_width=484, sync_width=840, reset_limit=848,
        fields=["model", "id", "channel", "temperature_C", "setpoint_C", "temperature_alarm", "timer",
                "timer_active", "timer_alarm", "meat", "taste"])
def burnhardbbq_decode(decoder, bitbuffer):
    bitbuffer.invert()

    # All three rows contain the same information. Return on first decoded row.
    ret = 0
    for i in range(bitbuffer.num_rows):
        # A row typically has 81 bits, but the last is just a coding artefact.
        if bitbuffer.bits_per_row[i] < 80 or bitbuffer.bits_per_row[i] > 81:
            ret = DECODE_ABORT_LENGTH
            continue

        b = bitbuffer.bb[i]

        # reduce false positives
        if b[0] == 0 and b[9] == 0:
            ret = DECODE_ABORT_EARLY
            continue

        # Sanity check (digest last byte).
        if lfsr_digest8_reflect(b, 9, 0x31, 0xf4) != b[9]:
            ret = DECODE_FAIL_MIC
            continue

        id_ = b[0]
        channel = b[1] & 0x07
        temp_alarm = int((b[1] & 0x80) > 7)
        timer_alarm = int((b[1] & 0x40) > 6)
        timer_active = int((b[1] & 0x10) > 4)
        setpoint_raw = ((b[7] & 0x0f) << 8) | b[6]
        temp_raw = ((b[7] & 0xf0) << 4) | b[8]
        setpoint_c = f32((setpoint_raw - 500) * f32(0.1))
        temp_c = f32((temp_raw - 500) * f32(0.1))

        timer_str = "%02x:%02x" % (b[3], b[4] & 0x7f)
        meat = _MEAT.get(b[5] >> 4, "")
        taste = _TASTE.get(b[5] & 0x0f, "")

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "BurnhardBBQ",
            "id", "ID", DATA_INT, id_,
            "channel", "Channel", DATA_INT, channel,
            "temperature_C", "Temperature", DATA_COND, temp_raw != 0, DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
            "setpoint_C", "Temperature setpoint", DATA_FORMAT, "%.0f C", DATA_DOUBLE, setpoint_c,
            "temperature_alarm", "Temperature alarm", DATA_INT, temp_alarm,
            "timer", "Timer", DATA_STRING, timer_str,
            "timer_active", "Timer active", DATA_INT, timer_active,
            "timer_alarm", "Timer alarm", DATA_INT, timer_alarm,
            "meat", "Meat", DATA_COND, meat != "", DATA_STRING, meat,
            "taste", "Taste", DATA_COND, taste != "", DATA_STRING, taste))
        return 1
    return ret
