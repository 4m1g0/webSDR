"""Steelmate TPMS.

Ported from rtl_433 src/devices/steelmate.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import add_bytes, f32, reflect_bytes
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_SANITY,
                         FSK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="steelmate", name="Steelmate TPMS", modulation=FSK_PULSE_MANCHESTER_ZEROBIT, short_width=50,
        long_width=50, reset_limit=120,
        fields=["type", "model", "id", "pressure_kPa", "temperature_C", "battery_mV", "alarm", "mic"])
def steelmate_callback(decoder, bitbuffer):
    preamble_pattern = bytes([0x00, 0x00, 0x7f])  # inverted, raw value is 0x5a
    # Loop through each row of data
    for row in range(bitbuffer.num_rows):
        # Payload is inverted Manchester encoded, and reversed MSB/LSB order
        row_len = bitbuffer.bits_per_row[row]

        # Length must be 72, 73, 208 or 209 bits to be considered a valid packet
        if row_len != 72 and row_len != 73 and row_len != 209 and row_len != 208:
            continue  # DECODE_ABORT_LENGTH

        # Valid preamble? (Note, the data is still wrong order at this point. Correct pre-amble: 0x00 0x00 0x01)
        bitpos = bitbuffer.search(row, 0, preamble_pattern, 24)
        if bitpos > row_len - 72:
            continue  # DECODE_ABORT_EARLY
        bitbuffer.invert()
        b = bytearray(9)
        bitbuffer.extract_bytes(row, bitpos, b, 72)

        reflect_bytes(b, 9)

        # Checksum is a sum of all the other values
        if (add_bytes(b[2:], 6) & 0xFF) != b[8]:
            continue  # DECODE_FAIL_MIC

        # Sensor ID
        id1 = b[3]
        id2 = b[4]

        # Pressure is stored as 32 * the Bar
        p1 = b[5]

        # Temperature is sent as degrees Celcius + 50.
        temp_c = b[6] - 50

        # Battery voltage is stored as 100*(3.9v-<volt>).
        b1 = b[7]
        battery_mv = 3900 - b1 * 10

        sensor_id = (id1 << 8) | id2
        pressure_kpa = f32(p1 * f32(3.125))  # as guessed in #3200

        sensor_idhex = "0x%04x" % sensor_id

        decoder.output_data(data_make(
            "type", "", DATA_STRING, "TPMS",
            "model", "", DATA_STRING, "Steelmate",
            "id", "", DATA_STRING, sensor_idhex,
            "pressure_kPa", "", DATA_FORMAT, "%.0f kPa", DATA_DOUBLE, pressure_kpa,
            "temperature_C", "", DATA_FORMAT, "%d C", DATA_INT, temp_c,
            "battery_mV", "", DATA_COND, b1 < 0xFE, DATA_INT, battery_mv,
            "alarm", "", DATA_COND, b1 == 0xFF, DATA_STRING, "fast leak",
            "alarm", "", DATA_COND, b1 == 0xFE, DATA_STRING, "slow leak",
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1

    # Was not a Steelmate TPMS after all
    return DECODE_FAIL_SANITY
