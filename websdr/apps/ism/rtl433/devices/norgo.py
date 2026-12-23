"""Norgo Energy NGE101 decoder.

Ported from rtl_433 src/devices/norgo.c (GPL-2.0-or-later), Copyright (C) 2019 jamaron.

Based on info and code from Jesper Hansen's pages (http://blog.bitheap.net/p/this-is-overview-of-data-norge-nge101.html).
Inverted OOK_PULSE_DMC modulation, 55 or 71 bit packets, LSbit first. The 55 bit packet carries the time between the last
two impulses, the 71 bit packet the impulse count since the transmitter started plus the low battery flag.
"""
from ..bit_util import reflect_bytes, u32, xor_bytes
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_DMC)
from ..output import data_make
from ..registry import device

CHECKSUM_TAPS = [
    0x4880, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000,
    0x2080, 0x4000, 0x4000, 0x4000, 0x4000, 0x4000, 0x4000,
]


def next_mask(mask):
    n_mask = (mask >> 1) & 0xFFFF
    for i in range(15):
        if mask & (1 << i):
            n_mask ^= CHECKSUM_TAPS[i]
    return n_mask


def calc_checksum(data, datalen):
    mask = 0x0001
    chks = 0

    for i in range(datalen - 1, 7, -1):
        mask = next_mask(mask)
        if (data[i // 8] >> (i % 8)) & 1:
            chks ^= mask
    return (chks >> 8) & 0xFF


@device(key="norgo", name="Norgo NGE101", modulation=OOK_PULSE_DMC, short_width=486, long_width=972,
        reset_limit=2100, sync_width=0, tolerance=120,
        fields=["model", "id", "channel", "gap", "impulses", "battery_ok", "mic"])
def norgo_decode(decoder, bitbuffer):
    b = bitbuffer.bb[0]

    if (bitbuffer.bits_per_row[0] != 56 and bitbuffer.bits_per_row[0] != 72 and bitbuffer.bits_per_row[0] != 55
            and bitbuffer.bits_per_row[0] != 71):
        decoder.logf(1, "norgo_decode", "wrong size of bit per row %d", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_LENGTH

    if b[0] != (~0xFA & 0xFF):
        decoder.log_bitbuffer(1, "norgo_decode", bitbuffer, "wrong preamble")
        return DECODE_ABORT_EARLY

    xor_byte = xor_bytes(b[1:], (bitbuffer.bits_per_row[0] - 15) // 8)
    if xor_byte != 0xff:  # before invert 0 is ff
        decoder.logf(1, "norgo_decode", "XOR fail (%02x)", xor_byte)
        return DECODE_FAIL_MIC

    bitbuffer.invert()  # inverted OOK_PULSE_DMC modulation
    reflect_bytes(b, (bitbuffer.bits_per_row[0] + 1) // 8)

    device_id = ((b[1] & 0xF0) >> 4) | ((b[2] & 0x0f) << 4)
    channel = ((b[1] & 0x0e) >> 1) + 1
    if 0 == (b[1] & 0x1):
        calc_chk = calc_checksum(b, 5 * 8)
        checksum = b[6]
        if calc_chk != checksum:
            decoder.logf(1, "norgo_decode", "wrong checksum %02X vs. %02X", calc_chk, checksum)
            return DECODE_FAIL_MIC

        impulse_gap = (b[2] >> 4) | (b[3] << 4) | ((b[4] & 0x7F) << 12)
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Norgo-NGE101",
            "id", "Device ID", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "gap", "Impulse gap", DATA_INT, impulse_gap,
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1
    else:
        calc_chk = calc_checksum(b, 7 * 8)
        checksum = b[8]
        if calc_chk != checksum:
            decoder.logf(1, "norgo_decode", "wrong checksum %02X vs. %02X", checksum, calc_chk)
            return DECODE_FAIL_MIC
        impulses = (b[2] >> 4) | (b[3] << 4) | (b[4] << 12) | (b[5] << 20) | ((b[6] & 0x3F) << 28)

        low_battery = (b[6] & 0x40) >> 6

        # Pulse count is totally 34 bits but we report only 32 bits, should be enough for the duration of battery.
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Norgo-NGE101",
            "id", "Id", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "impulses", "Impulses", DATA_INT, u32(impulses),
            "battery_ok", "Battery", DATA_INT, int(not low_battery),
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1
