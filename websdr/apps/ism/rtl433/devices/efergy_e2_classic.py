"""Efergy e2 classic (electricity meter).

Ported from rtl_433 src/devices/efergy_e2_classic.c (GPL-2.0-or-later), Copyright (C) 2015 Robert Högberg.

8 bytes: start bits (00), device id, learn mode / interval / battery, current (high, low, exponent), checksum.
Test codes: Current 4.64 A: {65}0cc055604a41030f8, Current 185.16 A: {65}0cc055605c9408798
"""
from ..bit_util import add_bytes, f32, s8, u8
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="efergy_e2_classic", name="Efergy e2 classic", modulation=FSK_PULSE_PWM, short_width=64,
        long_width=136, sync_width=500, gap_limit=200, reset_limit=400,
        fields=["model", "id", "battery_ok", "current", "interval", "learn", "mic"])
def efergy_e2_classic_callback(decoder, bitbuffer):
    num_bits = bitbuffer.bits_per_row[0]
    bytes_ = bitbuffer.bb[0]

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    # All known real captures are 64 or 65 bits (a spurious trailing bit sometimes gets recorded)
    if num_bits < 64 or num_bits > 65:
        return DECODE_ABORT_LENGTH

    # The data always starts with 0000 (or 1111 if gaps/pulses are mixed up).
    if (bytes_[0] & 0xf0) != 0xf0 and (bytes_[0] & 0xf0) != 0x00:
        return DECODE_ABORT_EARLY

    # Sometimes pulses and gaps are mixed up. If this happens, invert all bytes to get correct interpretation.
    if bytes_[0] & 0xf0:
        for i in range(8):
            bytes_[i] = ~bytes_[i] & 0xFF

    zero_count = 0
    for i in range(8):
        if bytes_[i] == 0:
            zero_count += 1
    if zero_count > 5:
        return DECODE_FAIL_SANITY  # too many Null bytes

    checksum = add_bytes(bytes_, 7)
    if checksum == 0:
        return DECODE_FAIL_SANITY  # reduce false positives
    if (checksum & 0xff) != bytes_[7]:
        return DECODE_FAIL_MIC

    address = (bytes_[2] << 8) | bytes_[1]
    learn = (bytes_[3] & 0x80) >> 7
    interval = u8((((bytes_[3] & 0x30) >> 4) + 1) * 6)
    battery = (bytes_[3] & 0x40) >> 6
    fact = u8(-s8(bytes_[6]) + 15)
    if fact < 7 or fact > 23:  # full range unknown so far
        return DECODE_FAIL_SANITY  # invalid exponent
    current_adc = f32(f32((bytes_[4] << 8) | bytes_[5]) / (1 << fact))

    data = data_make(
        "model", "", DATA_STRING, "Efergy-e2CT",
        "id", "Transmitter ID", DATA_INT, address,
        "battery_ok", "Battery", DATA_INT, int(bool(battery)),
        "current", "Current", DATA_FORMAT, "%.2f A", DATA_DOUBLE, current_adc,
        "interval", "Interval", DATA_FORMAT, "%ds", DATA_INT, interval,
        "learn", "Learning", DATA_STRING, "YES" if learn else "NO",
        "mic", "Integrity", DATA_STRING, "CHECKSUM",
        None)
    decoder.output_data(data)
    return 1
