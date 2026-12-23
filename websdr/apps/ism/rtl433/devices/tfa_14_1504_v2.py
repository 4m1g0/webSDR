"""TFA Dostmann 14.1504.V2 (30.3254.01) radio-controlled grill and meat thermometer.

Ported from rtl_433 src/devices/tfa_14_1504_v2.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Payload format: preamble {36} 0x7aaaaaa5c (only the tail {24}0xaaaa5c is used), flags {4}, temperature {12},
separator {8} 0xff, digest {16} (16-bit LFSR digest + final XOR).
"""
from ..bit_util import lfsr_digest16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

NUM_BITS_PREAMBLE = 24
NUM_BYTES_DATA = 5
OFFSET_MIC = NUM_BYTES_DATA - 2
NUM_BITS_DATA = NUM_BYTES_DATA * 8
NUM_BITS_TOTAL = NUM_BITS_PREAMBLE + NUM_BITS_DATA
NUM_BITS_MAX = NUM_BITS_TOTAL + 12


@device(key="tfa_14_1504_v2", name="TFA Dostmann 14.1504.V2 Radio-controlled grill and meat thermometer",
        modulation=FSK_PULSE_PCM, short_width=360, long_width=360, reset_limit=4096,
        fields=["model", "battery_ok", "probe_fail", "temperature_C", "mic"])
def tfa_14_1504_v2_decode(decoder, bitbuffer):
    preamble = bytes([0xaa, 0xaa, 0x5c])

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    row = 0
    available_bits = bitbuffer.bits_per_row[row]

    # optional optimization: early exit if row too short
    if available_bits < NUM_BITS_TOTAL:
        return DECODE_ABORT_EARLY  # considered "early" because preamble not checked

    # sync on preamble
    start_pos = bitbuffer.search(row, 0, preamble, NUM_BITS_PREAMBLE)
    available_bits -= start_pos
    if available_bits < NUM_BITS_PREAMBLE:
        return DECODE_ABORT_EARLY  # no preamble found

    # check min & max length
    if available_bits < NUM_BITS_TOTAL or available_bits > NUM_BITS_MAX:
        return DECODE_ABORT_LENGTH

    b = bytearray(NUM_BYTES_DATA)
    bitbuffer.extract_bytes(row, start_pos + NUM_BITS_PREAMBLE, b, NUM_BITS_DATA)

    flags = b[0] >> 4
    # ignore resync button
    if (flags & 0x5) == 0x5:
        return DECODE_FAIL_SANITY
    battery_ok = int((flags & 0x2) != 0)

    if b[2] != 0xff:
        return DECODE_FAIL_SANITY

    calc_mic = lfsr_digest16(b, OFFSET_MIC, 0x8810, 0x0d42) ^ 0x16eb
    data_mic = ((b[OFFSET_MIC] << 8) + b[OFFSET_MIC + 1]) & 0xFFFF
    if calc_mic != data_mic:
        return DECODE_FAIL_MIC

    # we discard the last 2 bits as those are always zero
    raw_temp_c = (((b[0] & 0xf) << 6) + (b[1] >> 2)) & 0xFFFF
    is_probe_connected = raw_temp_c != 0x1c0
    temp_c = float(raw_temp_c - 532)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "TFA-141504v2",
        "battery_ok", "Battery", DATA_INT, battery_ok,
        "probe_fail", "Probe failure", DATA_INT, int(not is_probe_connected),
        "temperature_C", "Temperature", DATA_COND, is_probe_connected, DATA_FORMAT, "%.0f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
