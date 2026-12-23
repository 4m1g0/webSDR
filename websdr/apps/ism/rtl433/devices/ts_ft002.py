"""TS-FT002 Wireless Ultrasonic Tank Liquid Level Meter With Temperature Sensor.

Ported from rtl_433 src/devices/ts_ft002.c (GPL-2.0-or-later), Copyright (C) 2019 Christian W. Zuckschwerdt <zany@triq.net>.
"""
from ..bit_util import f32, reflect_bytes, xor_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="ts_ft002", name="TS-FT002 Wireless Ultrasonic Tank Liquid Level Meter With Temperature Sensor",
        modulation=OOK_PULSE_PPM, short_width=464, long_width=948, gap_limit=1200, reset_limit=2000,
        fields=["model", "id", "depth_cm", "temperature_C", "transmit_s", "flags", "mic"])
def ts_ft002_decoder(decoder, bitbuffer):
    b = bytearray(9)

    if bitbuffer.bits_per_row[0] == 72:
        bitbuffer.extract_bytes(0, 0, b, 72)
    elif bitbuffer.bits_per_row[0] == 71:
        tmp = bytearray(8)
        bitbuffer.extract_bytes(0, 7, tmp, 64)
        b[1:9] = tmp
        b[0] = bitbuffer.bb[0][0] >> 1
    elif bitbuffer.bits_per_row[0] == 70:
        tmp = bytearray(8)
        bitbuffer.extract_bytes(0, 6, tmp, 64)
        b[1:9] = tmp
        b[0] = (bitbuffer.bb[0][0] >> 2) | 0x80
    else:
        return DECODE_ABORT_LENGTH

    chk = xor_bytes(b, 9)
    if chk:
        return DECODE_FAIL_MIC

    # reflect bits (also reverses nibbles)
    reflect_bytes(b, 8)

    id_ = b[1]
    type_ = b[2]
    depth = (b[3] << 4) | (b[4] & 0x0f)
    batt_low = b[4] >> 4
    transmit = b[5] >> 4
    temp_raw = (b[6] << 4) | (b[5] & 0x0f)
    temp_c = f32((temp_raw - 400) * f32(0.1))

    if (transmit & 0x07) == 0x07:
        transmit = 5
    elif (transmit & 0x08) == 0x08:
        transmit = 30
    elif transmit == 0:
        transmit = 180
    else:  # invalid
        transmit = 0

    if type_ != 0x11:
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "TS-FT002",
        "id", "Id", DATA_INT, id_,
        "depth_cm", "Depth", DATA_INT, depth,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "transmit_s", "Transmit Interval", DATA_INT, transmit,
        "flags", "Battery Flag?", DATA_INT, batt_low,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
