"""Watchman Sonic Advanced/Plus oil tank level monitor.

Ported from rtl_433 src/devices/oil_watchman_advanced.c (GPL-2.0-or-later), Copyright (C) 2023 Gareth Potter.

Tested: Watchman Sonic Advanced (model code 0x0401), Tekelek 0x0106, Tekelek TEK608A 0x0101. GFSK with 500 us pulses.
PRE:40b SYNC:16h LEN:8d MODEL:16h ID:24d 8h TEMP:8h ?:16h DEPTH:8d VER:32h CRC:16h (CRC-16 poly 0x8005 init 0).
"""
from ..bit_util import crc16, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

PREAMBLE_SYNC_LENGTH_BITS = 40
HEADER_LENGTH_BITS = 8
BODY_LENGTH_BITS = 128  # payload 14 byte + crc 2 byte, issue #3525


@device(key="oil_watchman_advanced", name="Watchman Sonic Advanced / Plus, Tekelek", modulation=FSK_PULSE_PCM,
        short_width=500, long_width=500, reset_limit=12500,  # allow 24 sequential 0-bit's
        fields=["model", "id", "version", "temperature_C", "depth_cm", "status", "mic"])
def oil_watchman_advanced_decode(decoder, bitbuffer):
    # no need to match all the preamble; include part of preamble, sync-word, length, message identifier
    preamble_pattern = bytes([0xaa, 0xaa, 0xaa, 0x2d, 0xd4, 0x0e])

    bitpos = 0
    events = 0

    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, PREAMBLE_SYNC_LENGTH_BITS + HEADER_LENGTH_BITS)
        if bitpos + BODY_LENGTH_BITS + 1 > bitbuffer.bits_per_row[0]:
            break

        bitpos += PREAMBLE_SYNC_LENGTH_BITS
        # get buffer including model ID, as we need this in CRC calculation
        msg = bytearray(18)
        # + 1 extra bit to shift the CRC in case of error
        bitbuffer.extract_bytes(0, bitpos, msg, BODY_LENGTH_BITS + HEADER_LENGTH_BITS + 1)
        bitpos += BODY_LENGTH_BITS + HEADER_LENGTH_BITS

        b = msg
        crc_msg = (b[15] << 8) | b[16]
        crc_calc = crc16(b, 15, 0x8005, 0)
        if crc_calc != crc_msg:
            # check with the extra bit and left shift crc 2 byte, issue #3525
            crc_msg2 = ((b[15] << 9) | (b[16] << 1) | (b[17] >> 7)) & 0xFFFF
            if crc_calc != crc_msg2:
                decoder.logf(2, "oil_watchman_advanced_decode", "failed CRC, calculated %04x, expected %04x", crc_calc,
                             crc_msg2)
                return DECODE_FAIL_MIC
            decoder.logf(2, "oil_watchman_advanced_decode", "CRC, calculated %04x, crc msg %04x, crc left shifted %04x",
                         crc_calc, crc_msg, crc_msg2)

        mcode = (b[1] << 8) | b[2]
        if mcode != 0x0401 and mcode != 0x0106 and mcode != 0x0101:
            decoder.logf(1, "oil_watchman_advanced_decode", "Unknown model code %04x", mcode)
            return DECODE_FAIL_SANITY

        # as printed on the side of the unit
        serial = (b[3] << 16) | (b[4] << 8) | b[5]
        status = b[6]
        temperature = f32(int((b[7] - 0x48) / 2))  # truncate to whole number
        depth = ((b[9] & 0x0f) << 8) | b[10]
        version = "%u.%u.%u.%u" % (b[11] & 0x0f, b[12] & 0x0f, b[13] & 0x0f, b[14] & 0x0f)

        decoder.output_data(data_make(
            "model", "Model", DATA_STRING, "Oil-SonicAdv",
            "id", "ID", DATA_FORMAT, "%08d", DATA_INT, serial,
            "version", "Version", DATA_STRING, version,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
            "depth_cm", "Depth", DATA_INT, depth,
            "status", "Status", DATA_FORMAT, "%02x", DATA_INT, status,
            "mic", "Integrity", DATA_STRING, "CRC"))
        events += 1
    return events
