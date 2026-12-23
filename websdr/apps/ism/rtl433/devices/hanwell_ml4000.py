"""Hanwell ML/RL4000-series Radiologger temperature/humidity sensor.

Ported from rtl_433 src/devices/hanwell_ml4000.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

FSK PWM, 434.052 MHz. 40 data bits, each byte bit-reversed: ``II HHHH TTTT hhhh|tttt CC`` (id, humidity and temperature
12 bit raw counts, additive checksum). Reports the raw counts; disabled by default (conversion unknown).
"""
from ..bit_util import reverse8
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="hanwell_ml4000", name="Hanwell ML/RL4000-series Radiologger temperature/humidity sensor",
        modulation=FSK_PULSE_PWM, short_width=1000, long_width=2000, sync_width=3000, reset_limit=10000, disabled=1,
        fields=["model", "id", "temperature_raw", "humidity_raw", "mic"])
def hanwell_ml4000_decode(decoder, bitbuffer):
    bitbuffer.invert()

    # the real 40-bit frame is always the last row; earlier rows are leftover sync/preamble noise
    if bitbuffer.num_rows < 1:
        return DECODE_ABORT_EARLY
    # 40 data bits, plus the trailing pulse if the demod kept it
    row = bitbuffer.num_rows - 1
    if bitbuffer.bits_per_row[row] < 40 or bitbuffer.bits_per_row[row] > 41:
        return DECODE_ABORT_LENGTH

    b = bytearray(5)
    bitbuffer.extract_bytes(row, 0, b, 40)
    for i in range(5):
        b[i] = reverse8(b[i])

    # Reject all zero bytes, they pass the checksum
    if not b[0] and not b[1] and not b[2] and not b[3] and not b[4]:
        return DECODE_FAIL_SANITY

    checksum = (b[0] + b[1] + b[2] + b[3]) & 0xff
    if checksum != b[4]:
        return DECODE_FAIL_MIC

    id_ = b[0]
    humidity_raw = (b[1] << 4) | (b[3] >> 4)
    temperature_raw = (b[2] << 4) | (b[3] & 0x0f)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Hanwell-ML4000",
        "id", "", DATA_INT, id_,
        "temperature_raw", "Temperature Raw", DATA_INT, temperature_raw,
        "humidity_raw", "Humidity Raw", DATA_INT, humidity_raw,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
