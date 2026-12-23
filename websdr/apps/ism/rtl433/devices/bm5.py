"""bm5-v2 12V Automotive Wireless Battery Monitor (sold as "ANCEL BM200" and "QUICKLYNKS BM5-D").

Ported from rtl_433 src/devices/bm5.c (GPL-2.0-or-later), Copyright (C) 2025 Cameron Murphy.

One message every 1-2 seconds at 433.92 MHz, inverted relative to the OOK_PWM output: 3 byte ID, battery state of health
and charging error flag, state of charge and cranking error flag, temperature magnitude and sign, current and previous
starting voltage (16 bit little endian, x1600), 8 bit checksum.
"""
from ..bit_util import add_bytes, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="bm5", name="bm5-v2 12V Battery Monitor", modulation=OOK_PULSE_PWM, short_width=225, long_width=675,
        reset_limit=6000,
        fields=["model", "id", "health_pct", "cranking_error", "charge_pct", "charging_error", "temperature_C",
                "battery_V", "starting_V", "mic"])
def bm5_decode(decoder, bitbuffer):
    b = bytearray(11)
    bitbuffer.invert()  # This device sends data inverted relative to the OOK_PWM decoder output.

    if bitbuffer.num_rows != 1:  # Only one message per transmission
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[0] != 88:  # 10 bytes data + 1 byte checksum)
        return DECODE_ABORT_LENGTH
    bitbuffer.extract_bytes(0, 0, b, len(b) * 8)

    # reduce false positives
    if b[0] == 0 and b[1] == 0 and b[2] == 0 and b[10] == 0:
        return DECODE_FAIL_MIC  # false positive
    # The sensor is battery powered, 0.0 V is not sensible
    if b[6] == 0 and b[7] == 0:
        return DECODE_FAIL_SANITY  # false positive
    # check for valid checksum
    if (add_bytes(b, 10) & 0xFF) != b[10]:
        return DECODE_FAIL_MIC  # failed checksum - invalid message

    id_ = (b[0] << 16) | (b[1] << 8) | b[2]
    soh = b[3] >> 1  # State of Health encoded in 1st 7 bits
    charging_error = b[3] & 0x01  # Charging error flag in bit 8 of byte 4
    soc = b[4] >> 1  # State pf Charge encoded in 1st 7 bits
    cranking_error = b[4] & 0x01  # Cranking error flag in bit 8 of byte 5
    temp = b[5] >> 1  # Temperature magnitude in degrees C in first 7 bits of byte 6
    temp_sign = b[5] & 0x01  # Temperature sign in bit 8 of byte 6
    volt1 = (b[7] << 8) | b[6]  # Current voltage
    volt2 = (b[9] << 8) | b[8]  # Previous starting voltage

    if temp_sign == 1:
        temp = -temp  # Invert temp value

    battery_volt = f32(volt1 * f32(0.000625))
    starting_volt = f32(volt2 * f32(0.000625))

    # soh/soc are documented to be 0-100 percent, and a decoded voltage far outside 0..20 V is implausible
    if soh > 100 or soc > 100 or battery_volt < 0.0 or battery_volt > 20.0 or starting_volt < 0.0 \
            or starting_volt > 20.0:
        decoder.logf(2, "bm5_decode", "implausible values: soh=%d soc=%d battery_V=%.2f starting_V=%.2f", soh, soc,
                     battery_volt, starting_volt)
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "BM5-v2",
        "id", "Device_ID", DATA_FORMAT, "%X", DATA_INT, id_,
        "health_pct", "State of Health", DATA_FORMAT, "%d %%", DATA_INT, soh,
        "cranking_error", "Cranking System Error", DATA_INT, cranking_error,
        "charge_pct", "State of Charge", DATA_FORMAT, "%d %%", DATA_INT, soc,
        "charging_error", "Charging System Error", DATA_INT, charging_error,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, float(temp),
        "battery_V", "Current Battery Voltage", DATA_FORMAT, "%.2f V", DATA_DOUBLE, battery_volt,
        "starting_V", "Starting Voltage", DATA_FORMAT, "%.2f V", DATA_DOUBLE, starting_volt,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
