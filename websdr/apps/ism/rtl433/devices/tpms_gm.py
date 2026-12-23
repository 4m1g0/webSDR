"""General Motors Aftermarket TPMS.

Ported from rtl_433 src/devices/tpms_gm.c (GPL-2.0-or-later), Copyright (C) 2025 Eric Blevins.

Data layout, 130 bits:  AAAAAAAAAAAAFFFFDDDDIIIIIIPPTTCCX

- A: preamble 0x000000000000, F: Flags, D: Device type or prefix, I: Device unique identifier, P: Pressure,
  T: Temperature, C: CheckSum, modulo 256
"""
from ..bit_util import f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="tpms_gm", name="GM-Aftermarket TPMS", modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=120,
        long_width=0, reset_limit=15600,
        fields=["model", "type", "id", "flags", "learn_mode", "battery_ok", "pressure_kPa", "temperature_C", "mic"])
def tpms_gm_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[0] != 130:
        return DECODE_ABORT_LENGTH

    # Buffer for extracted bytes
    b = bytearray(17)
    bitbuffer.extract_bytes(0, 0, b, 130)

    if bytes(b[:6]) != b"\x00" * 6:
        return DECODE_ABORT_EARLY

    # Checksum skips preamble
    computed_checksum = 0
    all_zero = 1
    for i in range(6, 15):
        computed_checksum = (computed_checksum + b[i]) & 0xFF
        all_zero &= int(b[i] == 0)
    if (computed_checksum & 0xFF) != b[15]:
        return DECODE_FAIL_MIC
    # An all-zero payload trivially passes the checksum; reject it
    if all_zero and b[15] == 0:
        return DECODE_FAIL_SANITY

    # Convert ID to an integer
    sensor_id = (b[8] << 32) | (b[9] << 24) | (b[10] << 16) | (b[11] << 8) | b[12]
    flags = (b[6] << 8) | b[7]

    pressure_raw = b[13]
    temperature_raw = b[14]

    pressure_kpa = f32(pressure_raw * 2.75)
    temperature_c = f32(float(temperature_raw - 60))

    bit8 = (flags >> 8) & 1
    bit1 = (flags >> 1) & 1
    bit0 = (flags >> 0) & 1

    learn_mode = int(bit8 == 0 and bit1 == 0 and bit0 == 0)
    battery_ok = int(not ((flags >> 5) & 1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "GM-Aftermarket",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_INT, sensor_id,
        "flags", "", DATA_INT, flags,
        "learn_mode", "", DATA_INT, learn_mode,
        "battery_ok", "", DATA_INT, battery_ok,
        "pressure_kPa", "", DATA_DOUBLE, pressure_kpa,
        "temperature_C", "", DATA_FORMAT, "%.0f C", DATA_DOUBLE, temperature_c,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
