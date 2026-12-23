"""Decoder for Gridstream RF devices produced by Landis & Gyr (915 MHz FSK PCM, 9.6k / 19.2k / 38.4k).

Ported from rtl_433 src/devices/gridstream.c (GPL-2.0-or-later), Copyright (C) 2023 krvmk.

Preamble 0xAAAA, syncword v4 ``0b0000000001 0b0111111111`` or v5 ``0b0000000001 0b11111111111``, then UART 8n1 coded
bytes. The CRC (poly 0x1021) init value depends on the utility provider: the known values are tried in turn.
"""
from ..bit_util import crc16, extract_bytes_uart_8n1
from ..constants import (DATA_COND, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

# (value, location, provider)
KNOWN_CRC_INIT = (
    (0xe623, "Kansas City MO", "Evergy-Missouri West"),
    (0x5fd6, "Dallas TX", "Oncor"),
    (0xD553, "Austin TX", "Austin Energy"),
    (0x45F8, "Dallas TX", "CoServ"),
    (0x62C1, "Quebec CAN", "Hydro-Quebec"),
    (0x23D1, "Seattle WA", "Seattle City Light"),
    (0x2C22, "Santa Barbara CA", "Southern California Edison"),
    (0x142A, "Washington", "Puget Sound Energy"),
    (0x47F7, "Pennsylvania", "PPL Electric"),
    (0x22c6, "Long Island NY", "PSEG Long Island"),
    (0x8819, "Alameda CA", "Alameda Municipal Power"),
    (0x4E2D, "Milwaukee WI", "We Energies"),
    (0x1D65, "Phoenix AZ", "APS"),
    (0xB9A9, "Mattoon IL", "Coles-Moultrie Electric Co-op"),
    (0xD1FF, "Newark NJ", "PSEG New Jersey"),
    (0xba1f, "Burleson TX", "United Cooperative Services"),
)

_PREAMBLE_V4 = bytes([0xAA, 0xAA, 0x00, 0x5F, 0xF0])
_PREAMBLE_V5 = bytes([0xAA, 0xAA, 0x00, 0x7F, 0xF8])

_FIELDS = ["model", "networkID", "location", "provider", "id", "subtype", "ci", "encrypted", "wanaddress",
           "destaddress", "uptime", "srclocation", "destlocation", "timestamp", "protoversion", "framedata", "mic"]


def gridstream_checksum(fulllength, length, bits, adjust):
    crc_count = 0
    crc_ok = 0

    # length covers the CI byte, payload and the 2-byte CRC: it must hold at least the CRC
    if length < 2 or (fulllength - 4 + adjust) < length:
        return DECODE_ABORT_LENGTH
    crc = (bits[2 + length + adjust] << 8) | bits[3 + length + adjust]
    while True:
        if crc16(bits[4 + adjust:], length - 2, 0x1021, KNOWN_CRC_INIT[crc_count][0]) == crc:
            crc_ok = 1
        else:
            crc_count += 1
        if not (crc_count < len(KNOWN_CRC_INIT) and crc_ok == 0):
            break

    if not crc_ok:
        return DECODE_FAIL_MIC
    return crc_count


def _hex(b, start, n):
    return "".join("%02x" % b[start + i] for i in range(n))


def gridstream_decode(decoder, bitbuffer):
    # Maximum data length is not yet known, but 256 should be a sufficient buffer size.
    b = bytearray(256)
    offset = bitbuffer.search(0, 0, _PREAMBLE_V4, 36) + 36
    if offset >= bitbuffer.bits_per_row[0]:
        offset = bitbuffer.search(0, 0, _PREAMBLE_V5, 37) + 37
        if offset >= bitbuffer.bits_per_row[0]:
            return DECODE_FAIL_SANITY
        num_bits = min(bitbuffer.bits_per_row[0] - offset, len(b) * 10)
        decoded_len = extract_bytes_uart_8n1(bitbuffer.bb[0], offset, num_bits, b)
        protocol_version = 5
    else:
        num_bits = min(bitbuffer.bits_per_row[0] - offset, len(b) * 10)
        decoded_len = extract_bytes_uart_8n1(bitbuffer.bb[0], offset, num_bits, b)
        protocol_version = 4

    if decoded_len < 5:
        return DECODE_FAIL_SANITY
    decoder.log_bitrow(1, "gridstream_decode", b, decoded_len * 8, "Decoded frame data")

    if b[0] == 0x2A:
        subtype = b[1]
        subtype_mod = 0
        if subtype == 0xD2:
            stream_len = b[2]
            subtype_mod = -1
        else:
            stream_len = (b[2] << 8) | b[3]

        # The CI (Control Information) byte is the first byte the CRC covers.
        ci = b[4 + subtype_mod]

        # A 0xD2 frame with CI 0x52 carries an AES-encrypted payload: surface it flagged as encrypted.
        if subtype == 0xD2 and ci == 0x52:
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "LandisGyr-GS",
                "subtype", "", DATA_INT, subtype,
                "protoversion", "", DATA_INT, protocol_version,
                "ci", "CI", DATA_INT, ci,
                "encrypted", "Encrypted", DATA_INT, 1))
            return 1

        crcidx = gridstream_checksum(decoded_len, stream_len, b, subtype_mod)
        if crcidx < 0:
            decoder.log(1, "gridstream_decode", "Bad CRC or unknown init value. ")
            if stream_len == 0x23 and subtype == 0xAA:
                decoder.log_bitrow(1, "gridstream_decode", b[4:], decoded_len * 8, "Use RevEng to find init value.")
            return DECODE_FAIL_MIC
        found_crc = "%04x" % KNOWN_CRC_INIT[crcidx][0]

        destwanaddress_str = ""
        srcwanaddress_str = ""
        srcaddress_str = ""
        destaddress_str = ""
        srcwanaddress = 0
        uptime = 0
        clock = 0

        if subtype == 0x55:
            destwanaddress_str = _hex(b, 5, 6)
            srcwanaddress_str = _hex(b, 11, 6)
            srcwanaddress = 1
            srcaddress_str = _hex(b, 24, 4)
            uptime = (b[18] << 24) | (b[19] << 16) | (b[20] << 8) | b[21]
        elif subtype == 0xD5:
            destaddress_str = _hex(b, 5, 4)
            srcaddress_str = _hex(b, 9, 4)
            if stream_len == 0x47:
                clock = (b[14] << 24) | (b[15] << 16) | (b[16] << 8) | b[17]
                uptime = (b[22] << 24) | (b[23] << 16) | (b[24] << 8) | b[25]
                srcwanaddress_str = _hex(b, 30, 6)
                srcwanaddress = 1

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "LandisGyr-GS",
            "networkID", "Network ID", DATA_STRING, found_crc,
            "location", "Location", DATA_STRING, KNOWN_CRC_INIT[crcidx][1],
            "provider", "Provider", DATA_STRING, KNOWN_CRC_INIT[crcidx][2],
            "subtype", "", DATA_INT, subtype,
            "protoversion", "", DATA_INT, protocol_version,
            "ci", "CI", DATA_INT, ci,
            "mic", "Integrity", DATA_STRING, "CRC",
            "id", "Source Meter ID", DATA_COND, subtype != 0xD2, DATA_STRING, srcaddress_str,
            "wanaddress", "Source Meter WAN ID", DATA_COND, srcwanaddress == 1, DATA_STRING, srcwanaddress_str,
            "destaddress", "Target Meter WAN ID", DATA_COND, subtype == 0x55, DATA_STRING, destwanaddress_str,
            "destaddress", "Target Meter ID", DATA_COND, subtype == 0xD5, DATA_STRING, destaddress_str,
            "timestamp", "Timestamp", DATA_COND, subtype == 0xD5 and stream_len == 0x47, DATA_INT, clock,
            "uptime", "Uptime", DATA_COND, uptime > 0, DATA_INT, uptime))
        # Return 1 if message successfully decoded
        return 1
    # Unknown type
    return 0


device(key="gridstream96", name="Landis & Gyr Gridstream Power Meters 9.6k", modulation=FSK_PULSE_PCM,
       short_width=104, long_width=104, reset_limit=20000, disabled=0, fields=_FIELDS)(gridstream_decode)
device(key="gridstream192", name="Landis & Gyr Gridstream Power Meters 19.2k", modulation=FSK_PULSE_PCM,
       short_width=52, long_width=52, reset_limit=20000, disabled=0, fields=_FIELDS)(gridstream_decode)
device(key="gridstream384", name="Landis & Gyr Gridstream Power Meters 38.4k", modulation=FSK_PULSE_PCM,
       short_width=22, long_width=22, reset_limit=20000, disabled=0, fields=_FIELDS)(gridstream_decode)
