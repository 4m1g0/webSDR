"""Baylan water meter with UM-1 RF module.

Ported from rtl_433 src/devices/baylan_um1.c (GPL-2.0-or-later), Copyright (C) 2026 Jarkko Lehti.

The module transmits every 15 seconds on about 867.96 MHz, 2-FSK, 38.4 kbps NRZ (CC110x style framing; use
``-f 868M -s 1M``). Frame after preamble ``0xaa`` and the sync word ``d391 d391``: meter ID (BCD, 4 bytes, least
significant byte first), volume in 0.1 m3 (BCD, 4 bytes, LSB first), CRC-16 (poly 0x8005, init 0xffff).
"""
from ..bit_util import crc16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def bcd_le_valid(b, n):
    for i in range(n):
        if (b[i] & 0x0f) > 9 or (b[i] >> 4) > 9:
            return 0
    return 1


def bcd_le_decode(b, n):
    v = 0
    for i in range(n - 1, -1, -1):
        v = (v * 100 + (b[i] >> 4) * 10 + (b[i] & 0x0f)) & 0xFFFFFFFF
    return v


@device(key="baylan_um1", name="Baylan water meter with UM-1 RF module (-f 868M -s 1M)", modulation=FSK_PULSE_PCM,
        short_width=26, long_width=26, reset_limit=1000, fields=["model", "id", "volume_m3", "mic"])
def baylan_um1_decode(decoder, bitbuffer):
    fn = "baylan_um1_decode"
    preamble = bytes([0xaa, 0xd3, 0x91, 0xd3, 0x91])

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    pos = bitbuffer.search(0, 0, preamble, len(preamble) * 8)
    if pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY
    pos += len(preamble) * 8
    if pos + 10 * 8 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH

    b = bytearray(10)
    bitbuffer.extract_bytes(0, pos, b, 10 * 8)
    decoder.log_bitrow(1, fn, b, 10 * 8, "frame")

    crc = crc16(b, 8, 0x8005, 0xffff)
    if crc != (b[8] << 8 | b[9]):
        decoder.logf(1, fn, "CRC invalid %04x != %02x%02x", crc, b[8], b[9])
        return DECODE_FAIL_MIC

    if not bcd_le_valid(b, 8):
        decoder.log(1, fn, "invalid BCD digits")
        return DECODE_FAIL_SANITY

    id_ = bcd_le_decode(b[0:], 4)
    volume = bcd_le_decode(b[4:], 4)
    id_str = "%08u" % id_

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Baylan-UM1",
        "id", "Meter ID", DATA_STRING, id_str,
        "volume_m3", "Volume", DATA_FORMAT, "%.1f m3", DATA_DOUBLE, volume * 0.1,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
