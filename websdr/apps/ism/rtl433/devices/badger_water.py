"""Badger ORION water meter.

Ported from rtl_433 src/devices/badger_water.c (GPL-2.0-or-later), Copyright (C) 2022 Nicko van Someren.

Single-frequency models, 916.45 MHz, 100 kbps NRZ FSK (use at least ``-s 1200k``). The low-level encoding is much the
same as M-Bus mode T (4:6 "3of6" coding); the payload is: device ID (3 bytes, little-endian), flags, meter reading
(3 bytes, little-endian, gallons), flags, CRC-16 (poly 0x3D65).
"""
from ..bit_util import crc16
from ..bitbuffer import bitrow_get_byte
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

_PREAMBLE_PATTERN = bytes([0x54, 0x3D])

# Mapping from 6 bits to 4 bits. "3of6" coding used for Mode T
_3OF6 = {22: 0x0, 13: 0x1, 14: 0x2, 11: 0x3, 28: 0x4, 25: 0x5, 26: 0x6, 19: 0x7, 44: 0x8, 37: 0x9, 38: 0xA, 35: 0xB,
         52: 0xC, 49: 0xD, 50: 0xE, 41: 0xF}


def badger_decode_3of6(byte):
    return _3OF6.get(byte, 0xFF)  # 0xFF: Error


def badger_decode_3of6_buffer(bits, bit_offset, output):
    """Decode the DC-free 4:6 encoding; returns 1 on a decoding error (like C, which the caller never checks)."""
    for n in range(10):
        nibble_h = badger_decode_3of6(bitrow_get_byte(bits, n * 12 + bit_offset) >> 2)
        nibble_l = badger_decode_3of6(bitrow_get_byte(bits, n * 12 + bit_offset + 6) >> 2)
        if (nibble_h | nibble_l) > 15:
            return 1
        output[n] = (nibble_h << 4) | nibble_l
    return 0


@device(key="badger_orion", name="Badger ORION water meter, 100kbps (-f 916.45M -s 1200k)",
        modulation=FSK_PULSE_PCM, short_width=10, long_width=10, reset_limit=1000,
        fields=["model", "id", "flags_1", "volume_gal", "flags_2", "mic"])
def badger_orion_decode(decoder, bitbuffer):
    fn = "badger_orion_decode"
    data_in = bytearray(10)  # Data from Physical layer decoded to bytes

    # Validate package length
    if bitbuffer.bits_per_row[0] < (16 + 12 * 10) or bitbuffer.bits_per_row[0] > (128 + 16 + 12 * 10 + 96):
        return DECODE_ABORT_LENGTH

    # Find the preamble
    bit_offset = bitbuffer.search(0, 0, _PREAMBLE_PATTERN, len(_PREAMBLE_PATTERN) * 8)
    if bit_offset + 12 * 10 >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY
    decoder.log_bitbuffer(2, fn, bitbuffer, "Preamble found at: %u" % bit_offset)
    bit_offset += len(_PREAMBLE_PATTERN) * 8  # skip preamble

    if badger_decode_3of6_buffer(bitbuffer.bb[0], bit_offset, data_in) < 0:
        return DECODE_FAIL_MIC

    crc_read = (data_in[8] << 8) | data_in[9]
    crc_calc = ~crc16(data_in, 8, 0x3D65, 0) & 0xFFFF
    if crc_calc != crc_read:
        decoder.logf(1, fn, "Badger ORION: CRC error: Calculated 0x%X, Read 0x%X", crc_calc, crc_read)
        return DECODE_FAIL_MIC

    device_id = data_in[0] | (data_in[1] << 8) | (data_in[2] << 16)
    flags_1 = data_in[3]
    volume = data_in[4] | (data_in[5] << 8) | (data_in[6] << 16)
    flags_2 = data_in[7]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Badger-ORION",
        "id", "ID", DATA_INT, device_id,
        "flags_1", "Flags-1", DATA_INT, flags_1,
        "volume_gal", "Volume", DATA_INT, volume,
        "flags_2", "Flags-2", DATA_INT, flags_2,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
