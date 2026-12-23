"""Decoder for EN2058 four probe temperature sensor (FSK_PCM, 100 us bit width).

Ported from rtl_433 src/devices/en2058.c (GPL-2.0-or-later), Copyright (C) 2026 Steven Walter.

Layout: PPPP aa aa aa aa aa ca ca III TT TT TT TT aa CC ffff...ffff SS SS ffff (30 bit preamble, 24 bit id, four 16 bit
temperatures in F with offset 900 and scale 10, checksum, filler, sequence counter), repeated nine times back to back.
"""
from ..bit_util import add_bytes, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="en2058", name="EN2058 four probe temperature sensor", modulation=FSK_PULSE_PCM, short_width=100,
        long_width=100, reset_limit=4000,
        fields=["model", "id", "temperature1_F", "temperature2_F", "temperature3_F", "temperature4_F", "sequence",
                "mic"])
def en2058_sensor_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < 174:
        return DECODE_ABORT_LENGTH

    offset = 0

    # A full packet may contain up to 9 repeats (not technically rows because there's no pause between them)
    for _ in range(9):
        preamble = bytes([0xff, 0xfe, 0, 0])
        offset = bitbuffer.search(0, offset, preamble, 30)
        if offset >= bitbuffer.bits_per_row[0]:
            return DECODE_ABORT_EARLY  # no (more) preamble found
        offset += 30  # skip this preamble on the next iteration

        # Before decoding anything, check that all data is present, all the way through and including the fixed
        # filler. Omit the sequence counter and final filler because apparently the sequence counter is optional.
        if offset + 56 + 24 + 16 + 8 + 8 + 144 > bitbuffer.bits_per_row[0]:
            return DECODE_ABORT_LENGTH

        id_bytes = bytearray(3)
        bitbuffer.extract_bytes(0, offset + 56, id_bytes, 24)
        id_ = (id_bytes[0] << 16) | (id_bytes[1] << 8) | id_bytes[2]

        # Validate the checksum
        data_bytes = bytearray(10)
        bitbuffer.extract_bytes(0, offset + 80, data_bytes, 80)
        checksum = (0x56 + add_bytes(id_bytes, 3) + add_bytes(data_bytes, 8)) & 0xff
        if checksum != data_bytes[9]:
            decoder.log(1, "en2058_sensor_decode", "checksum fail")
            continue

        # Extract and validate the temperatures (specified range -4 to +572 F and 0x00c8 (-70 F) sentinel)
        rawtemp = bytearray(2)
        temp_raw = []
        temps = []
        for k in range(4):
            bitbuffer.extract_bytes(0, offset + 80 + 16 * k, rawtemp, 16)
            raw = (rawtemp[0] << 8) | rawtemp[1]
            temp_raw.append(raw)
            temps.append(f32((raw - 900) * f32(0.1)))

        # Assume values below 0x100 are status codes, 0x00c8 is "disconnected"
        for k in range(4):
            if temp_raw[k] >= 0xff and (temps[k] < f32(-4.0) or temps[k] > f32(572.0)):
                return DECODE_FAIL_SANITY

        # Sequence counter, sent as a duplicated byte 304 bits past the ID/temperature/checksum block, increments by
        # 2 per repeat. Only present if this repeat wasn't cut off early.
        has_sequence = int(offset + 320 <= bitbuffer.bits_per_row[0])
        sequence = 0
        if has_sequence:
            seq_bytes = bytearray(2)
            bitbuffer.extract_bytes(0, offset + 304, seq_bytes, 16)
            sequence = seq_bytes[0]

        data = data_make(
            "model", "", DATA_STRING, "EN2058",
            "id", "", DATA_INT, id_,
            "temperature_1_F", "Temperature 1", DATA_COND, temp_raw[0] != 0x00c8, DATA_FORMAT, "%.1f F",
            DATA_DOUBLE, temps[0],
            "temperature_2_F", "Temperature 2", DATA_COND, temp_raw[1] != 0x00c8, DATA_FORMAT, "%.1f F",
            DATA_DOUBLE, temps[1],
            "temperature_3_F", "Temperature 3", DATA_COND, temp_raw[2] != 0x00c8, DATA_FORMAT, "%.1f F",
            DATA_DOUBLE, temps[2],
            "temperature_4_F", "Temperature 4", DATA_COND, temp_raw[3] != 0x00c8, DATA_FORMAT, "%.1f F",
            DATA_DOUBLE, temps[3],
            "sequence", "Sequence", DATA_COND, has_sequence, DATA_INT, sequence,
            "mic", "Integrity", DATA_STRING, "CHECKSUM",
            None)
        decoder.output_data(data)
        return 1
    return DECODE_FAIL_MIC
