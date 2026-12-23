"""TR-502MSV remote smart socket controller for RC-710DX.

Ported from rtl_433 src/devices/tr_502msv.c (GPL-2.0-or-later), Copyright (C) 2024 Filip Kosecek <filip.kosecek@gmail.com>.

21-bit data packet, repeated up to 4 times:

    PIIIIIII IIIIISSS OCRUU

- P: 1-bit preamble, always 1; I: 12-bit device id; S: 3-bit socket id; O: 1-bit on/off; C: 1-bit command;
  R: 1-bit reserved, always 0; U: 2-bit checksum
"""
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="tr_502msv", name="TR-502MSV remote smart socket controller", modulation=OOK_PULSE_PWM, short_width=740,
        long_width=1400, tolerance=70, reset_limit=84000, fields=["model", "id", "socket_id", "command", "mic"])
def tr502msv_decode(decoder, bitbuffer):
    commands = ["OFF", "BRIGHT", "ON", "DIM"]
    sockets = ["1", "3", "2", "4", "ALL"]

    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] != 21:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[0]

    if (b[0] & 0x80) == 0:  # preamble bit
        return DECODE_ABORT_EARLY

    if (b[2] & 0x20) != 0:  # reserved bit
        return DECODE_FAIL_SANITY

    device_id = ((b[0] & 0x7f) << 5) | (b[1] >> 3)
    socket_id = b[1] & 0x07
    on_off = (b[2] & 0x80) >> 7
    command = (b[2] & 0x40) >> 6
    chk1 = (b[2] & 0x10) >> 4
    chk0 = (b[2] & 0x08) >> 3

    s2 = (socket_id >> 2) & 1
    s1 = (socket_id >> 1) & 1
    s0 = socket_id & 1
    if chk1 != (command ^ s2 ^ s0) or chk0 != (on_off ^ s1):
        return DECODE_FAIL_MIC

    if socket_id % 2 == 0:
        socket_str = sockets[socket_id >> 1]
    elif socket_id == 0x7:
        socket_str = sockets[4]
    else:
        return DECODE_FAIL_SANITY

    command_str = commands[(on_off << 1) | command]

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "TR-502MSV",
        "id", "Device ID", DATA_FORMAT, "%u", DATA_INT, device_id,
        "socket_id", "Socket", DATA_STRING, socket_str,
        "command", "Command", DATA_STRING, command_str,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
