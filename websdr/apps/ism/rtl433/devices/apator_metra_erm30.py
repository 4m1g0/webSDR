"""Apator Metra E-RM 30 Water meter.

Ported from rtl_433 src/devices/apator_metra_erm30.c (GPL-2.0-or-later), Copyright (C) 2025 Alex Carp,
Copyright (C) 2026 Bruno Octau.

E-RM 30 (water meter, 19 byte payload) uses the same protocol as the E-ITN 30. Frames are transmitted with a preamble (0xaa 0xaa ...), followed by the 0x699a syncword, whitened with the IBM
code, CRC-16 (poly 0x8005, init 0xFFFF) over the unwhitened data and a payload encrypted by nibble substitution.
"""
from ..bit_util import crc16, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

MAX_LEN = 22  # 1 Byte LEN + 19 Byte MSG + 2 Byte CRC
CRC_LEN = 2
LEN_LEN = 1

IBM_WHITEN_KEY = bytes([0xff, 0xe1, 0x1d, 0x9a, 0xed, 0x85, 0x33, 0x24, 0xea, 0x7a, 0xd2, 0x39, 0x70, 0x97, 0x57,
                        0x0a, 0x54, 0x7d, 0x2d, 0xd8, 0x6d, 0x0d])
NIBBLE_MAP = (0x0, 0x7, 0xf, 0x9, 0xe, 0xd, 0x3, 0x4, 0x2, 0x6, 0xc, 0xb, 0x1, 0x8, 0xa, 0x5)


@device(key="apator_metra_erm30", name="Apator Metra E-RM 30 water meter", modulation=FSK_PULSE_PCM,
        short_width=25, long_width=25, reset_limit=5000,
        fields=["model", "id", "len", "volume_m3", "date", "mic"])
def apator_metra_erm30_decode(decoder, bitbuffer):
    fn = "apator_metra_erm30_decode"
    preamble = bytes([0xaa, 0xaa, 0x69, 0x9a])  # preamble + sync word

    if bitbuffer.num_rows != 1:
        decoder.logf(1, fn, "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_ABORT_EARLY

    start_pos = bitbuffer.search(0, 0, preamble, 8 * len(preamble))
    if start_pos == bitbuffer.bits_per_row[0]:
        decoder.log(1, fn, "Preamble Sync word not found")
        return DECODE_ABORT_EARLY  # no preamble and / or sync word detected

    lenb = bytearray(1)
    bitbuffer.extract_bytes(0, start_pos + 8 * len(preamble), lenb, 8)
    decoder.logf(1, fn, "MSG LEN: %d", lenb[0])
    length = lenb[0] ^ 0xff
    if length != 0x13:
        decoder.logf(1, fn, "MSG LEN does not match 19: %d", length)
        return DECODE_ABORT_EARLY  # unknown model

    frame = bytearray(MAX_LEN)  # uint8_t max bytes + 2 bytes crc + 1 byte length
    # get frame (length field and CRC16 non included in len)
    bitbuffer.extract_bytes(0, start_pos + 8 * len(preamble), frame, 8 * MAX_LEN)

    # Unwhiten the data coded with IBM Whitening Algorithm LFSR, simple XOR is enough to decode.
    for i in range(length + CRC_LEN + LEN_LEN):
        frame[i] ^= IBM_WHITEN_KEY[i]
    decoder.log_bitrow(1, fn, frame, 8 * MAX_LEN, "Unwhitened")

    frame_crc = frame[length + 1] << 8 | frame[length + 2]
    computed_crc = crc16(frame, length + LEN_LEN, 0x8005, 0xffff)
    if frame_crc != computed_crc:
        decoder.logf(1, fn, "CRC 16 does not match, current %04x, expected %04x", frame_crc, computed_crc)
        return DECODE_FAIL_MIC

    p = bytearray(MAX_LEN)
    # decrypt the message, nibble substitution
    for i in range(2 * length):
        bitshift = 0 if (i % 2) else 4
        nibble_encr = (frame[1 + (i // 2)] >> bitshift) & 0x0f
        nibble_decr = NIBBLE_MAP[nibble_encr]
        p[i // 2] |= (nibble_decr << bitshift) & 0xFF
    decoder.log_bitrow(1, fn, p, 8 * length, "MSG Decoded")

    id_ = ((p[3] << 24 | p[2] << 16 | p[1] << 8 | p[0]) ^ 0x30000000) & 0xFFFFFFFF
    vol_raw = ((p[7] << 24 | p[6] << 16 | p[5] << 8 | p[4]) & 0x0fffffff) >> 3
    volume = f32(vol_raw / f32(1000.0))
    date = p[16] << 8 | p[15]
    day = date & 0x1f
    month = (date >> 5) & 0x0f
    year = (date >> 9) & 0x7f
    date_str = "%04d-%02d-%02d" % (2000 + year, month, day)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "ApatorMetra-ERM30",
        "id", "ID", DATA_FORMAT, "%09d", DATA_INT, id_,
        "len", "Frame length", DATA_INT, length,
        "volume_m3", "Volume", DATA_FORMAT, "%.3f m3", DATA_DOUBLE, volume,
        "date", "Date", DATA_STRING, date_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
