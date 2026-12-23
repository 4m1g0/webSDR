"""SimpliSafe Gen 3 protocol.

Ported from rtl_433 src/devices/simplisafe_gen3.c (GPL-2.0-or-later), Copyright (C) 2021 Christian W. Zuckschwerdt.
"""
from ..bit_util import crc16
from ..bitbuffer import bitrow_hex
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="simplisafe_gen3", name="SimpliSafe Gen 3 Home Security System", modulation=FSK_PULSE_PCM,
        short_width=208, long_width=208, reset_limit=7000,
        fields=["model", "id", "msg_type", "ctr", "cmac", "encr", "mic"])
def simplisafe_gen3_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0x93, 0x0b, 0x51, 0xde])  # 32 bit

    bitpos = bitbuffer.search(0, 0, preamble_pattern, 32) + 32
    if bitpos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY

    # a row needs to have at least 1+21+2 bytes
    if bitpos + 24 * 8 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH

    b = bytearray(27)  # for length 21 to 24 (plus 3)
    bitbuffer.extract_bytes(0, bitpos, b, 27 * 8)

    # The row must start with length indicator of 21, 22, or 24 (0x15, 0x16, 0x18)
    if b[0] not in (0x15, 0x16, 0x18):
        return DECODE_ABORT_EARLY

    len_ = b[0]  # verified to be 21, 22, or 24
    msg_type = b[1]
    id_ = (b[2] << 24) | (b[3] << 16) | (b[4] << 8) | b[5]
    ctr = (b[8] << 16) | (b[7] << 8) | b[6]  # note: little endian
    cmac = (b[9] << 24) | (b[10] << 16) | (b[11] << 8) | b[12]
    encr = bitrow_hex(b[13:], (len_ - 12) * 8)

    chk = crc16(b, len_ + 3, 0x8005, 0xffff)
    if chk:
        decoder.log_bitrow(1, "simplisafe_gen3_decode", b, (len_ + 3) * 8, "crc failed (%04x)" % chk)
        return DECODE_FAIL_MIC

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "SimpliSafe-Gen3",
        "id", "ID", DATA_FORMAT, "%08x", DATA_INT, id_,
        "msg_type", "Type", DATA_FORMAT, "%02x", DATA_INT, msg_type,
        "ctr", "Counter", DATA_FORMAT, "%06x", DATA_INT, ctr,
        "cmac", "CMAC", DATA_FORMAT, "%08x", DATA_INT, cmac,
        "encr", "Encrypted", DATA_STRING, encr,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
