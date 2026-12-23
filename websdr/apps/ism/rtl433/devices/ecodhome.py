"""Decoder for EcoDHOME Smart Socket and MCEE Solar monitor.

Ported from rtl_433 src/devices/ecodhome.c (GPL-2.0-or-later), Copyright (C) 2020 Christian W. Zuckschwerdt.

FSK PCM with 250 us bit width. Example data (PV transmitter):
    {144}aaaaaa 2dd4 8c74 d4b9 3eb3 223844 51 550000
Checksum: add all bytes after the sync word (plus 0x35 for the transmitter) (mod 0xff).
"""
from ..bit_util import add_bytes, u8
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="ecodhome", name="EcoDHOME Smart Socket and MCEE Solar monitor", modulation=FSK_PULSE_PCM,
        short_width=250, long_width=250, reset_limit=6000,
        fields=["model", "id", "message_type", "message_subtype", "power_W", "raw", "mic"])
def ecodhome_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xaa, 0xaa, 0x2d, 0xd4])
    msg = bytearray(13)

    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < 128:
        decoder.logf(2, "ecodhome_decode", "to few bits (%u)", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_LENGTH  # unrecognized

    start_pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    start_pos += len(preamble_pattern) * 8
    if start_pos >= bitbuffer.bits_per_row[0]:
        decoder.log(2, "ecodhome_decode", "preamble not found")
        return DECODE_ABORT_EARLY  # no preamble found
    if start_pos + 12 * 8 >= bitbuffer.bits_per_row[0]:
        decoder.logf(2, "ecodhome_decode", "message too short (%u)", bitbuffer.bits_per_row[0] - start_pos)
        return DECODE_ABORT_LENGTH  # message too short

    bitbuffer.extract_bytes(0, start_pos, msg, len(msg) * 8)
    decoder.log_bitrow(2, "ecodhome_decode", msg, len(msg) * 8, "MSG")

    id_ = (msg[0] << 24) | (msg[1] << 16) | (msg[2] << 8) | msg[3]
    m_type = (msg[4] << 8) | msg[5]
    m_subtype = (msg[6] << 8) | msg[7]  # only Smart Socket

    if m_type == 0x7700:
        sum_ = add_bytes(msg, 11)  # socket
        if (sum_ & 0xff) != msg[11]:
            decoder.logf(2, "ecodhome_decode", "checksum fail %02x vs %02x", sum_, msg[9])
            return DECODE_FAIL_MIC
        if msg[10] != 0x53:
            decoder.logf(2, "ecodhome_decode", "wrong stop byte %02x", msg[10])
            return DECODE_FAIL_SANITY

        raw = (msg[8] << 8) | msg[9]
        power_w = (msg[9] << 8) | msg[8]

        data = data_make(
            "model", "", DATA_STRING, "EcoDHOME-SmartSocket",
            "id", "", DATA_FORMAT, "%08x", DATA_INT, id_,
            "message_type", "Message Type", DATA_FORMAT, "%04x", DATA_INT, m_type,
            "message_subtype", "Message Subtype", DATA_FORMAT, "%04x", DATA_INT, m_subtype,
            "power_W", "Power", DATA_COND, m_subtype == 0x414b, DATA_FORMAT, "%.1f W", DATA_DOUBLE, float(power_w),
            "raw", "Raw data", DATA_FORMAT, "%06x", DATA_INT, raw,
            "mic", "Integrity", DATA_STRING, "CHECKSUM",
            None)
    else:
        sum_ = add_bytes(msg, 9) + 0x35  # transmitter
        if (sum_ & 0xff) != msg[9]:
            decoder.logf(2, "ecodhome_decode", "checksum fail %02x vs %02x", sum_, msg[9])
            return DECODE_FAIL_MIC
        if msg[10] != 0x55:
            decoder.logf(2, "ecodhome_decode", "wrong stop byte %02x", msg[10])
            return DECODE_FAIL_SANITY
        if msg[11] != 0x00:
            decoder.logf(2, "ecodhome_decode", "wrong poststop byte %02x", msg[11])
            return DECODE_FAIL_SANITY

        raw = (msg[6] << 16) | (msg[7] << 8) | msg[8]
        power_w = (u8(msg[7] - 0x33) << 8) | u8(msg[6] - 0x33)

        data = data_make(
            "model", "", DATA_STRING, "EcoDHOME-Transmitter",
            "id", "", DATA_FORMAT, "%08x", DATA_INT, id_,
            "message_type", "Message Type", DATA_FORMAT, "%04x", DATA_INT, m_type,
            "power_W", "Power", DATA_COND, m_type == 0x3eb3, DATA_FORMAT, "%.1f W", DATA_DOUBLE, float(power_w),
            "raw", "Raw data", DATA_FORMAT, "%06x", DATA_INT, raw,
            "mic", "Integrity", DATA_STRING, "CHECKSUM",
            None)

    decoder.output_data(data)
    return 1
