"""TFA Marbella Pool Thermometer.

Ported from rtl_433 src/devices/tfa_marbella.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, lfsr_digest8_reflect
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="tfa_marbella", name="TFA Marbella Pool Thermometer", modulation=FSK_PULSE_PCM, short_width=105,
        long_width=105, reset_limit=2000, fields=["model", "id", "counter", "battery_ok", "temperature_C", "mic"])
def tfa_marbella_callback(decoder, bitbuffer):
    bitpos = 0
    msg = bytearray(11)

    preamble_pattern = bytes([0xaa, 0x2d, 0xd4])

    start_pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)

    if bitpos == bitbuffer.bits_per_row[0]:
        return DECODE_FAIL_SANITY

    bitbuffer.extract_bytes(0, start_pos, msg, len(msg) * 8)

    if msg[9] != 0xAA:
        return DECODE_FAIL_SANITY

    # Rev-Galois with gen 0x31 and key 0x31
    ic = lfsr_digest8_reflect(msg[3:], 7, 0x31, 0x31)
    if ic != msg[10]:
        return DECODE_FAIL_MIC

    decoder.log_bitbuffer(1, "tfa_marbella_callback", bitbuffer, "")

    temp_raw = (msg[7] << 4) | (msg[8] >> 4)
    temp_c = f32((temp_raw - 400) * f32(0.1))
    battery_low = (msg[6] >> 7) & 0x01
    counter = (msg[6] >> 1) & 0x07
    serialnr = (msg[3] << 16) | (msg[4] << 8) | msg[5]

    serialnr_str = "%06x" % serialnr

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "TFA-Marbella",
        "id", "", DATA_STRING, serialnr_str,
        "counter", "", DATA_INT, counter,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
