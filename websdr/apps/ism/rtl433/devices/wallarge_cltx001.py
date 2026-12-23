"""WallarGe CLTX001 Outdoor Temperature Sensor.

Ported from rtl_433 src/devices/wallarge_cltx001.c (GPL-2.0-or-later), Copyright (C) 2026 Dennis Kehrig.
"""
from ..bit_util import add_bytes, f32, parity8, s16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

BITS_PER_ROW = 56
BYTES_PER_ROW = 7
DATA_BYTES = 5


@device(key="wallarge_cltx001", name="WallarGe CLTX001 Outdoor Temperature Sensor", modulation=OOK_PULSE_PWM,
        tolerance=75, short_width=250, long_width=500, gap_limit=650, reset_limit=1250,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "test", "mic"])
def wallarge_cltx001_decode(decoder, bitbuffer):
    return_value = DECODE_ABORT_LENGTH

    for row_index in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row_index] != BITS_PER_ROW:
            continue

        b = bitbuffer.bb[row_index]
        for i in range(BYTES_PER_ROW):
            b[i] = ~b[i] & 0xFF

        checksum = add_bytes(b, DATA_BYTES) & 0xFF
        if b[6] != checksum:
            return_value = DECODE_FAIL_MIC
            continue

        parity_byte = b[5]
        parity_valid = 1
        if parity_byte & 0x07:
            parity_valid = 0
        else:
            for byte_index in range(DATA_BYTES):
                if parity8(b[byte_index]) == ((parity_byte >> (7 - byte_index)) & 1):
                    parity_valid = 0
                    break

        if not parity_valid:
            return_value = DECODE_FAIL_MIC
            continue

        sensor_id = (b[0] << 8) | b[1]
        battery_low = (b[3] & 0x80) >> 7
        test_mode = (b[3] & 0x40) >> 6
        channel = (b[3] & 0x30) >> 4
        temp_raw = s16(((b[3] & 0x0F) << 12) | (b[4] << 4))
        temp_c = (temp_raw >> 4) * f32(0.1)

        decoder.output_data(data_make(
            "model", "Model", DATA_STRING, "WallarGe-CLTX001",
            "id", "Sensor ID", DATA_INT, sensor_id,
            "channel", "Channel", DATA_INT, channel + 1,
            "battery_ok", "Battery", DATA_COND, battery_low, DATA_INT, int(not battery_low),
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
            "test", "Test?", DATA_COND, test_mode, DATA_INT, test_mode,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return_value = 1
        break

    return return_value
