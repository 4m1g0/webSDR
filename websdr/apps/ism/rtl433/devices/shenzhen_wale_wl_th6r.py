"""Shenzhen Wale WL-TH6R Temperature & Humidity Sensor.

Ported from rtl_433 src/devices/shenzhen_wale_wl_th6r.c (GPL-2.0-or-later), Copyright (C) 2026 Dennis Kehrig.

FCC ID 2A2X7-WL-TH6R, typically bundled with Tuya Wi-Fi base stations (WL-TH16-R). PWM, preamble 01010101 + STOP, then a
72 bit payload + STOP five times in a row. Nine bytes with whitening: 24 bit id, int16 temperature (0.1 C), humidity,
battery %, pairing bit + cycle counter, MIC. Only rows that occur at least twice are reported.
"""
from ..bit_util import add_bytes, f32, s16, xor_bytes
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

BITS_PER_ROW = 72
BYTES_PER_ROW = 9
DATA_BYTES_PER_ROW = 7


@device(key="shenzhen_wale_wl_th6r", name="Shenzhen Wale WL-TH6R Temperature & Humidity Sensor",
        modulation=OOK_PULSE_PWM, tolerance=50, short_width=365, long_width=605, gap_limit=780, reset_limit=4000,
        fields=["model", "id", "battery_ok", "battery_pct", "temperature_C", "humidity", "pairing", "cycle", "mic"])
def shenzhen_wale_wl_th6r_decode(decoder, bitbuffer):
    fn = "shenzhen_wale_wl_th6r_decode"
    # Pick the first row with at least 72 bits that occurs at least twice (ignoring additional bits)
    row = bitbuffer.find_repeated_prefix(2, BITS_PER_ROW)

    if row < 0:
        decoder.logf(2, fn, "No row with at least 72 bits occurred at least twice")
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[row] > BITS_PER_ROW + 1:
        decoder.logf(2, fn, "Row index %d has too many bits (%u)", row, bitbuffer.bits_per_row[row])
        return DECODE_ABORT_LENGTH

    # Pointer through which we will access the bytes in the selected row
    b = bitbuffer.bb[row]

    # Invert just the bits in this row
    for i in range(BYTES_PER_ROW):
        b[i] = ~b[i] & 0xFF

    # Dewhiten the data
    for i in range(7):
        b[i] ^= b[7]

    # Calculate the MIC value
    xor = xor_bytes(b, DATA_BYTES_PER_ROW)
    sum_ = add_bytes(b, DATA_BYTES_PER_ROW)
    mic = 0xA5 ^ xor ^ (sum_ & 0xFF) ^ (sum_ >> 8)  # 0xA5 = 1010 0101

    # Ignore rows with an invalid MIC value
    if b[8] != mic:
        decoder.logf(2, fn, "Row index %d has MIC %u, expected %u", row, b[8], mic)
        return DECODE_FAIL_MIC

    # The temperature is an int16_t starting in b[3], stored as multiples of 0.1 C
    temp_raw = s16((b[3] << 8) | b[4])
    temp_c = f32(temp_raw * f32(0.1))
    # The sensor's specified temperature range is -20 C to 60 C.
    if temp_c < -20.0 or temp_c > 60.0:
        decoder.logf(2, fn, "Row index %d has implausible temperature: %.1f C", row, temp_c)
        return DECODE_FAIL_SANITY

    # Extract the relative humidity (percentage); the base station rejects values > 127
    humidity_pct = b[5]
    if humidity_pct > 127:
        decoder.logf(2, fn, "Row index %d has implausible humidity: %u%%", row, humidity_pct)
        return DECODE_FAIL_SANITY

    # Combine b[0], b[1] and b[2] into a single sensor ID.
    sensor_id = (b[0] << 16) | (b[1] << 8) | b[2]

    # Battery level (percentage, can be 0% = ~2.3V, can be > 100% = ~3.0V).
    battery_pct = b[6]

    # Extract the pairing mode bit
    pairing = b[7] >> 7
    # Cycle counter (0-64), capped to the expected range
    cycle = 0x40 if (b[7] & 0x40) else (b[7] & 0x3F)

    decoder.logf(2, fn, "Row index %d is valid", row)

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "WL-TH6R",
        "id", "Sensor ID", DATA_FORMAT, "%06X", DATA_INT, sensor_id,
        "battery_ok", "Battery", DATA_COND, battery_pct < 20, DATA_INT, 0,  # the app notifies below 20%
        "battery_pct", "Battery level", DATA_FORMAT, "%d %%", DATA_INT, battery_pct,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%d %%", DATA_INT, humidity_pct,
        "pairing", "Pairing?", DATA_COND, pairing, DATA_INT, pairing,
        "cycle", "Cycle", DATA_INT, cycle,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
