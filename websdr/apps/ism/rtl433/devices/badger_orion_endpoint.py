"""Orion Water Endpoint Meter (Badger Meter Inc, GIF2014W-OSE and GIF2020OCECNA).

Ported from rtl_433 src/devices/badger_orion_endpoint.c (GPL-2.0-or-later), Copyright (C) 2025 Bruno OCTAU, klyubin.

Frequency hopping 902-928 MHz, FSK PCM (needs ``-s 1600k``). The message is encoded using the IBM Whitening Algorithm
(a fixed XOR key here) followed by a CRC-16 (poly 0x8005, init 0xFFFF). Layout after unwhitening: length, 4 fixed bytes,
serial number (little-endian), flags, reading and daily reading (little-endian, scale 10 gallon), fixed 0x10, CRC.
"""
from ..bit_util import crc16
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

PREAMBLE_BYTELEN = 6
DATA_BYTELEN = 23
PREAMBLE_BITLEN = 48  # 6*8
DATA_BITLEN = 184  # 23*8
MSG_MIN_BITLEN = 232  # PREAMBLE+DATA
MSG_MAX_BITLEN = 290  # PREAMBLE+DATA+TRAILING_BITS

_PREAMBLE_PATTERN = bytes([0xaa, 0xaa, 0xec, 0x62, 0xec, 0x62])
_IBM_WHITEN_KEY = bytes([0xff, 0xe1, 0x1d, 0x9a, 0xed, 0x85, 0x33, 0x24, 0xea, 0x7a, 0xd2, 0x39, 0x70, 0x97, 0x57,
                         0x0a, 0x54, 0x7d, 0x2d, 0xd8, 0x6d, 0x0d, 0xba])

_MODELS = (
    (30000000, 59999999, "ME or SE"),
    (60000000, 69999999, "Mobile M"),
    (70000000, 89999999, "Classic (CE)"),
    (110000000, 119999999, "LTE"),
    (120000000, 129999999, "LTE-M or LTE-MS"),
    (130000000, 139999999, "C or CS"),
    (140000000, 148999999, "HLA"),
    (149000000, 149999999, "HLC"),
    (150000000, 159999999, "HLB"),
    (160000000, 169999999, "HLD"),
    (170000000, 179999999, "HLFX"),
    (180000000, 189999999, "HLG"),
)

_FIELDS = ["model", "id", "endpoint_model", "leaking", "reading", "daily_reading", "flags_1", "flags_2", "mic"]


@device(key="orion_endpoint",
        name="Orion Endpoint from Badger Meter, GIF2014W-OSE, water meter, hopping from 904.4 Mhz to 924.6Mhz "
             "(-s 1600k)",
        modulation=FSK_PULSE_PCM, short_width=10, long_width=10, reset_limit=1000, fields=_FIELDS)
@device(key="orion_endpoint_2020",
        name="Orion Endpoint from Badger Meter, GIF2020OCECNA, water meter, hopping from 904.4 Mhz to 924.6Mhz "
             "(-s 1600k)",
        modulation=FSK_PULSE_PCM, short_width=5, long_width=5, reset_limit=1000, fields=_FIELDS)
def orion_endpoint_decode(decoder, bitbuffer):
    fn = "orion_endpoint_decode"
    if bitbuffer.num_rows > 1:
        decoder.logf(1, fn, "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_FAIL_SANITY

    msg_len = bitbuffer.bits_per_row[0]
    if msg_len < MSG_MIN_BITLEN or msg_len > MSG_MAX_BITLEN:
        decoder.logf(1, fn, "Message length error: must be between 232 and 290 bits, found %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    offset = bitbuffer.search(0, 0, _PREAMBLE_PATTERN, PREAMBLE_BITLEN)
    if offset >= msg_len:
        decoder.log(1, fn, "Sync word not found")
        return DECODE_ABORT_EARLY
    offset += PREAMBLE_BITLEN
    if (msg_len - offset) < DATA_BITLEN:
        decoder.logf(1, fn, "Expected %d bits, Packet too short: %d bits", DATA_BITLEN, msg_len - offset)
        return DECODE_ABORT_LENGTH

    b = bytearray(DATA_BYTELEN)
    bitbuffer.extract_bytes(0, offset, b, DATA_BITLEN)

    # Unwhiten the data coded with IBM Whitening Algorithm LFSR (a fixed XOR key).
    for i in range(DATA_BYTELEN):
        b[i] ^= _IBM_WHITEN_KEY[i]
    decoder.log_bitrow(2, fn, b, DATA_BITLEN, "Unwhiten MSG")

    if crc16(b, DATA_BYTELEN, 0x8005, 0xffff):
        decoder.log(1, fn, "CRC 16 do not match")
        return DECODE_FAIL_MIC
    decoder.log_bitrow(2, fn, b, DATA_BITLEN, "Valid MSG")

    id_ = (b[8] << 24 | b[7] << 16 | b[6] << 8 | b[5]) & 0xFFFFFFFF
    flags_1 = b[9] << 16 | b[10] << 8 | b[11]
    leaking = (b[10] & 0x20) >> 5
    reading_raw = (b[15] << 24 | b[14] << 16 | b[13] << 8 | b[12]) & 0xFFFFFFFF
    daily_raw = (b[19] << 24 | b[18] << 16 | b[17] << 8 | b[16]) & 0xFFFFFFFF
    flags_2 = b[20]

    # Define Endpoint Model
    endpoint_model = "Unknown Model"
    for lo, hi, name in _MODELS:
        if lo <= id_ <= hi:
            endpoint_model = name
            break

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Orion-Endpoint",
        "id", "", DATA_INT, id_,
        "endpoint_model", "Endpoint Model", DATA_STRING, endpoint_model,
        "leaking", "Leaking", DATA_INT, leaking,
        "reading", "Reading", DATA_INT, reading_raw,
        "daily_reading", "Daily Reading", DATA_COND, daily_raw, DATA_INT, daily_raw,
        "flags_1", "Flags-1", DATA_FORMAT, "%06x", DATA_INT, flags_1,
        "flags_2", "Flags-2", DATA_FORMAT, "%02x", DATA_INT, flags_2,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
