"""IBIS vehicle information beacon (used in public transportation).

Ported from rtl_433 src/devices/ibis_beacon.c (GPL-2.0-or-later), Copyright (C) 2017 Christian W. Zuckschwerdt <zany@triq.net>.

The packet is 28 manchester encoded bytes with a Preamble of 0xAAB and 16-bit CRC, containing a company ID,
vehicle ID, (door opening) counter, and various flags.
"""
from ..bit_util import crc16
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="ibis_beacon", name="IBIS beacon", modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=30, long_width=0,
        reset_limit=100, fields=["model", "id", "counter", "code", "mic"])
def ibis_beacon_callback(decoder, bitbuffer):
    search = bytes([0xAB])  # preamble is 0xAAB
    # 224 bits data + 12 bits preamble
    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < 232 or bitbuffer.bits_per_row[0] > 250:
        return DECODE_ABORT_LENGTH  # Unrecognized data
    pos = bitbuffer.search(0, 0, search, 8)
    if pos > 26:
        return DECODE_ABORT_EARLY  # short buffer or preamble not found
    pos += 8  # skip preamble
    length = bitbuffer.bits_per_row[0] - pos
    # we want 28 bytes (224 bits)
    if length < 224:
        return DECODE_ABORT_LENGTH  # short buffer
    length = 224  # cut the last pulse
    msg = bytearray(32)
    bitbuffer.extract_bytes(0, pos, msg, length)
    crc_calculated = crc16(msg, 26, 0x8005, 0x0000)
    crc = (msg[26] << 8) | msg[27]
    if crc != crc_calculated:
        return DECODE_FAIL_MIC  # bad crc
    id_ = ((msg[5] & 0x0f) << 12) | (msg[6] << 4) | ((msg[7] & 0xf0) >> 4)
    counter = (msg[20] << 24) | (msg[21] << 16) | (msg[22] << 8) | msg[23]
    code_str = "".join("%02x" % msg[i] for i in range((length + 7) // 8))
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "IBIS-Beacon",
        "id", "Vehicle No.", DATA_INT, id_,
        "counter", "Counter", DATA_INT, counter,
        "code", "Code data", DATA_STRING, code_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
