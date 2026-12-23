"""Revolt NC-5462 Energy Meter.

Ported from rtl_433 src/devices/revolt_nc5462.c (GPL-2.0-or-later), Copyright (C) 2023 Nicolai Hess.

433.92 MHz, pulse width modulation with start bit/delimiter, 104 data bits: 11 data bytes (button flag + id, voltage,
current, frequency, power, power factor, energy) + byte sum.
"""
from ..bit_util import add_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="revolt_nc5462", name="Revolt NC-5642 Energy Meter", modulation=OOK_PULSE_PWM, short_width=200,
        long_width=320, sync_width=10024, reset_limit=272,
        fields=["model", "id", "voltage_V", "current_A", "frequency_Hz", "power_W", "power_factor_VA", "energy_kWh",
                "button", "mic"])
def revolt_nc5462_decode(decoder, bitbuffer):
    bitbuffer.invert()

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[0] != 104:
        return DECODE_ABORT_EARLY

    b = bitbuffer.bb[0]

    sum_ = add_bytes(b, 11)
    if sum_ == 0:
        return DECODE_FAIL_SANITY
    chk = b[11]
    if (sum_ & 0xff) != chk:
        return DECODE_FAIL_MIC

    button = b[0] >> 7
    id_ = ((b[0] & 0x7f) << 8) | b[1]
    voltage = b[2]
    current = b[4] | b[3] << 8
    frequency = b[5]
    power = b[7] | b[6] << 8
    pf = b[8]
    energy = b[10] | b[9] << 8

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Revolt-NC5462",
        "id", "House Code", DATA_INT, id_,
        "voltage_V", "Voltage", DATA_FORMAT, "%d V", DATA_INT, voltage,
        "current_A", "Current", DATA_FORMAT, "%.2f A", DATA_DOUBLE, current * 0.01,
        "frequency_Hz", "Frequency", DATA_FORMAT, "%d Hz", DATA_INT, frequency,
        "power_W", "Power", DATA_FORMAT, "%.2f W", DATA_DOUBLE, power * 0.1,
        "power_factor_VA", "Power factor", DATA_FORMAT, "%.2f VA", DATA_DOUBLE, pf * 0.01,
        "energy_kWh", "Energy", DATA_FORMAT, "%.2f kWh", DATA_DOUBLE, energy * 0.01,
        "button", "Button", DATA_INT, button,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
