"""Quinetic Switches and Sensors.

Ported from rtl_433 src/devices/quinetic.c (GPL-2.0-or-later), Copyright (C) 2024 Nick Parrott.

Frame layout: ...PPPP SS IISCC (preamble, 16 bit sync word 0xA4 0x23, 16 bit device id, 8 bit action, 16 bit CRC-16
AUG-CCITT over IIS). FSK_PCM, nominal pulse width 10 us. Disabled by default (needs frequency 433.4 MHz, 1024k
sample rate).
"""
from ..bit_util import crc16
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="quinetic", name="Quinetic", modulation=FSK_PULSE_PCM, short_width=10, long_width=10, reset_limit=120,
        tolerance=1, disabled=1, fields=["model", "id", "channnel", "mic"])
def quinetic_switch_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] < 110 or bitbuffer.bits_per_row[0] > 140:
        return DECODE_ABORT_LENGTH

    packet_syncword = bytes([0xA4, 0x23])

    syncword_bitindex = bitbuffer.search(0, 0, packet_syncword, 16)
    if syncword_bitindex >= bitbuffer.bits_per_row[0]:
        decoder.logf(1, "quinetic_switch_decode", "Sync-Word not found")
        return DECODE_ABORT_EARLY

    b = bytearray(5)
    bitbuffer.extract_bytes(0, syncword_bitindex + 16, b, 5 * 8)

    crc = crc16(b, 5, 0x1021, 0x1D0F)
    if crc != 0:
        decoder.logf(1, "quinetic_switch_decode", "CRC failure")
        return DECODE_FAIL_MIC

    # Switch-Channel (Button): 192 = generic release, 1..3 = press (B1/B2/B3)
    switch_channel = b[2]
    if switch_channel == 192:
        # Ignore "button release": button number unknown.
        return DECODE_ABORT_EARLY

    id_ = (b[0] << 8) | b[1]

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Quinetic",
        "id", "ID", DATA_FORMAT, "%04x", DATA_INT, id_,
        "channel", "Channel", DATA_INT, switch_channel,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
