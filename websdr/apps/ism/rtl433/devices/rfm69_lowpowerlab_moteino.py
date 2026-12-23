"""RFM69 decoder as used on LowPowerLabs Moteino boards.

Ported from rtl_433 src/devices/rfm69_lowpowerlab_moteino.c (GPL-2.0-or-later), Copyright (C) 2025 Ian Cockett
<cockettian@gmail.com>.

Generic decoder for RFM69 radio modules (run with ``-s 1000k``): preamble aaaaaa, sync word 2d64, length byte,
destination, source, control byte, payload, CRC16. Encryption must be disabled in the sketch.
"""
from ..bit_util import crc16
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

LENGTH_POS = 5
DST_ID_POS = 6
SRC_ID_POS = 7
DATA_START_POS = 9

HEADER_LENGTH = 6
MAX_LENGTH = 65
BUF_LENGTH = 72


@device(key="rfm69_lowpowerlab_moteino", name="RFM69 LowPowerLab Moteino board (-s 1000k)", modulation=FSK_PULSE_PCM,
        short_width=18, long_width=18, reset_limit=400, fields=["model", "id", "gateway_id", "msg", "mic"])
def rfm69_fsk_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0x2d])  # 8 bits

    message = bytearray(BUF_LENGTH)  # sync word, header, payload and CRC
    payload = bytearray(MAX_LENGTH)  # length byte and payload

    posn = bitbuffer.search(0, 0, preamble_pattern, 8)

    if posn < 24 or posn > 28:
        return DECODE_ABORT_EARLY  # Can't find bit position of sync word

    # Extract the full message into our aligned buffer. Include 3x8 bits of sync word before the preamble
    bitbuffer.extract_bytes(0, posn - 24, message, BUF_LENGTH * 8)

    payload_len = message[LENGTH_POS]

    # The length byte and payload must fit the payload buffer, the CRC must fit the message buffer
    if payload_len + 1 > MAX_LENGTH or HEADER_LENGTH + payload_len + 2 > BUF_LENGTH:
        return DECODE_ABORT_LENGTH  # message junk
    if posn - 24 + (HEADER_LENGTH + payload_len + 2) * 8 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH  # message truncated

    # we need to include the length byte in the CRC calculation
    bitbuffer.extract_bytes(0, posn + 16, payload, (payload_len + 1) * 8)

    # found the polynomial values in an old Semtech application note.
    crc = ~crc16(payload, payload_len + 1, 0x1021, 0x1d0f) & 0xffff

    if (crc >> 8) != message[HEADER_LENGTH + payload_len + 0] or (crc & 0x00ff) != message[HEADER_LENGTH + payload_len + 1]:
        decoder.log(2, "rfm69_fsk_decode", "CRC check failed")
        return DECODE_FAIL_MIC

    if message[SRC_ID_POS] == 0x02:
        message[HEADER_LENGTH + payload_len] = 0x00  # remove the checksum which is still at the end of the message buffer

        node_id = message[DST_ID_POS]
        gateway_id = message[SRC_ID_POS]

        # sprintf("%.30s"): a C string of at most 30 characters
        raw = bytes(message[DATA_START_POS:])
        raw = raw.split(b"\x00", 1)[0][:30]
        message_str = raw.decode("utf-8", errors="replace")

        decoder.output_data(data_make(
            "model", "Model", DATA_STRING, "Moteino-RFM69",
            "id", "Node Id", DATA_INT, node_id,
            "gateway_id", "Gateway Id", DATA_INT, gateway_id,
            "msg", "Message", DATA_STRING, message_str,
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1

    return 0
