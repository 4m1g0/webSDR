"""Somfy io-homecontrol devices, e.g. Velux remote controller KI 313.

Ported from rtl_433 src/devices/somfy_iohc.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import crc16lsb, extract_bytes_uart_8n1
from ..bitbuffer import bitrow_hex
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="somfy_iohc", name="Somfy io-homecontrol", modulation=FSK_PULSE_PCM, short_width=26, long_width=26,
        reset_limit=300,  # UART encoding has at most 9 0's, nominal 234 us.
        fields=["model", "id", "dst_id", "msg_type", "msg", "mode", "version", "counter", "mac", "flag_end",
                "flag_start", "flag_mode", "flag_beacon", "flag_routed", "flag_lpm", "mic"])
def somfy_iohc_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0x57, 0xfd, 0x99])

    b = bytearray(1 + 31 + 2)  # Length, payload, CRC

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    offset = bitbuffer.search(0, 0, preamble_pattern, 24) + 24
    if offset >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY
    num_bits = bitbuffer.bits_per_row[0] - offset

    num_bits = min(num_bits, len(b) * 10)

    len_ = extract_bytes_uart_8n1(bitbuffer.bb[0], offset, num_bits, b)
    if len_ < 11:
        return DECODE_ABORT_LENGTH

    # Control byte 1: end_flag:1 start_flag:1 protocol_mode:1 frame_length:5
    msg_len = b[0] & 0x1f
    if len_ < msg_len + 3:
        return DECODE_ABORT_LENGTH
    if msg_len < 8:
        return DECODE_ABORT_LENGTH
    len_ = msg_len + 3

    msg_end_flag = (b[0] & 0x80) >> 7
    msg_start_flag = (b[0] & 0x40) >> 6
    msg_protocol_mode = (b[0] & 0x20) >> 5

    # Control byte 2: use_beacon:1 is_routed:1 low_power_mode:1 protocol_version:3
    msg_use_beacon = (b[1] & 0x80) >> 7
    msg_is_routed = (b[1] & 0x40) >> 6
    msg_low_power_mode = (b[1] & 0x20) >> 5
    msg_protocol_version = b[1] & 0x03

    # Addresses
    msg_dst_addr = (b[2] << 16) | (b[3] << 8) | b[4]
    msg_src_addr = (b[5] << 16) | (b[6] << 8) | b[7]

    # Command ID
    msg_cmd_id = b[8]

    # optional fields
    msg_seq_nr = 0
    msg_mac = ""

    data_length = msg_len - 8
    if msg_protocol_mode == 0 or data_length < 8:
        msg_data = bitrow_hex(b[9:], data_length * 8)
    else:
        data_length -= 8
        msg_data = bitrow_hex(b[9:], data_length * 8)
        msg_seq_nr = (b[9 + data_length] << 8) | b[9 + data_length + 1]
        msg_mac = bitrow_hex(b[9 + data_length + 2:], 6 * 8)

    # calculate and verify checksum
    if crc16lsb(b, len_, 0x8408, 0x0000) != 0:  # unreflected poly 0x1021
        return DECODE_FAIL_MIC

    decoder.log_bitrow(2, "somfy_iohc_decode", b, len_ * 8,
                       "offset %u, num_bits %u, len %d, msg_len %d" % (offset, num_bits, len_, msg_len))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Somfy-IOHC",
        "id", "Source", DATA_FORMAT, "%06x", DATA_INT, msg_src_addr,
        "dst_id", "Target", DATA_FORMAT, "%06x", DATA_INT, msg_dst_addr,
        "msg_type", "Command", DATA_FORMAT, "%02x", DATA_INT, msg_cmd_id,
        "msg", "Message", DATA_STRING, msg_data,
        "mode", "Mode", DATA_STRING, "One-way" if msg_protocol_mode else "Two-way",
        "version", "Version", DATA_INT, msg_protocol_version,
        "counter", "Counter", DATA_COND, msg_protocol_mode == 1, DATA_INT, msg_seq_nr,
        "mac", "MAC", DATA_COND, msg_protocol_mode == 1, DATA_STRING, msg_mac,
        "flag_end", "End flag", DATA_INT, msg_end_flag,
        "flag_start", "Start flag", DATA_INT, msg_start_flag,
        "flag_mode", "Mode flag", DATA_INT, msg_protocol_mode,
        "flag_beacon", "Beacon flag", DATA_INT, msg_use_beacon,
        "flag_routed", "Routed flag", DATA_INT, msg_is_routed,
        "flag_lpm", "LPM flag", DATA_INT, msg_low_power_mode,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
