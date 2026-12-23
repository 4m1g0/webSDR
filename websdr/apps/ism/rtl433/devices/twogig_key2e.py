"""2GIG-KEY2E-345 encrypted 4-button keyfob.

Ported from rtl_433 src/devices/twogig_key2e.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

Same OOK/Manchester-zerobit family and 24-bit raw preamble (0x555556) as the Honeywell/2Gig sensors, but a 72-bit
(post-preamble) frame: 32 bit encrypted id, constant 0x25, 16 bit encrypted status, 16 bit CRC (poly 0x8005, init 0x4c57).
Ships disabled until the payload can be decoded.
"""
from ..bit_util import crc16
from ..bitbuffer import BitBuffer
from ..constants import (DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="twogig_key2e", name="2GIG-KEY2E-345 encrypted keyfob", modulation=OOK_PULSE_PCM, short_width=136,
        long_width=136, reset_limit=408, disabled=1, fields=["model", "encrypted_id", "encrypted_status", "mic"])
def twogig_key2e_decode(decoder, bitbuffer):
    preamble_pattern = b"\x55\x55\x56"
    row = 0

    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[row] < 96:
        return DECODE_ABORT_LENGTH

    raw_len = bitbuffer.bits_per_row[row]
    b = bytearray(9)

    raw_pos = bitbuffer.search(row, 0, preamble_pattern, 24)
    if raw_pos + 24 >= raw_len:
        return DECODE_ABORT_EARLY

    decoded = BitBuffer()
    bitbuffer.manchester_decode(row, raw_pos + 24, decoded, 72)
    if decoded.bits_per_row[0] < 72:
        return DECODE_ABORT_LENGTH

    b[:9] = decoded.bb[0][:9]

    if b[4] != 0x25:
        return DECODE_ABORT_EARLY

    crc_calc = crc16(b, 7, 0x8005, 0x4c57)
    crc_recv = (b[7] << 8) | b[8]
    if crc_calc != crc_recv:
        return DECODE_FAIL_MIC

    enc_id = "%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3])
    enc_status = "%02x%02x" % (b[5], b[6])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "TwoGig-KEY2E345",
        "encrypted_id", "Encrypted ID", DATA_STRING, enc_id,
        "encrypted_status", "Encrypted Status", DATA_STRING, enc_status,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
