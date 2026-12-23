"""Mueller Hot Rod water meter.

Ported from rtl_433 src/devices/mueller_hotrod.c (GPL-2.0-or-later), Copyright (C) 2024 Christian W. Zuckschwerdt
<zany@triq.net>, Copyright (C) 2024 Bruno OCTAU (ProfBoc75).

FSK_PCM; sync word 0xfeb100, then 32 bit device ID, 7 nibble BCD volume (US gallons), 4 bit flag, CRC-8 (poly 0x07,
init 0x00, xorout 0x55).
"""
from ..bit_util import crc8
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="mueller_hotrod", name="Mueller Hot Rod water meter", modulation=FSK_PULSE_PCM, short_width=26,
        long_width=26, reset_limit=2500, fields=["model", "id", "volume_gal", "flag", "mic"])
def mueller_hotrod_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xfe, 0xb1, 0x00])

    if bitbuffer.num_rows != 1:
        decoder.log(2, "mueller_hotrod_decode", "Row check failed")
        return DECODE_ABORT_EARLY

    # 3 byte for the sync word + 9 byte for data = 96 bits in total, too short if less
    if bitbuffer.bits_per_row[0] < 96:
        decoder.log(2, "mueller_hotrod_decode", "Len before preamble check failed")
        return DECODE_ABORT_LENGTH

    # Find the preamble
    pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    if (pos + 9 * 8) >= bitbuffer.bits_per_row[0]:
        decoder.log(2, "mueller_hotrod_decode", "Len after preamble check failed")
        return DECODE_ABORT_EARLY

    b = bytearray(9)
    bitbuffer.extract_bytes(0, pos + 24, b, 72)  # 9 x 8 bit
    decoder.log_bitrow(1, "mueller_hotrod_decode", b, len(b) * 8, "MSG")

    # poly 0x07, init 0x00, xorout 0x55
    crc_calc = crc8(b, 8, 0x07, 0x00) ^ 0x55
    if crc_calc != b[8]:
        decoder.logf(2, "mueller_hotrod_decode", "CRC check failed : %0x %0x", b[8], crc_calc)
        return 0

    id_str = "%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3])

    # 7 nibbles BCD (28 bit) = volume_gal
    volume = (((b[4] & 0xf0) >> 4) * 1000000 + (b[4] & 0x0f) * 100000 + ((b[5] & 0xf0) >> 4) * 10000
              + (b[5] & 0x0f) * 1000 + ((b[6] & 0xf0) >> 4) * 100 + (b[6] & 0x0f) * 10 + ((b[7] & 0xf0) >> 4))
    flag = b[7] & 0x0f

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Mueller-HotRod",
        "id", "", DATA_STRING, id_str,
        "volume_gal", "Volume", DATA_FORMAT, "%u gal", DATA_INT, volume,
        "flag", "Flag", DATA_FORMAT, "%x", DATA_INT, flag,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
