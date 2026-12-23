"""Elero bidirectional 868/915 MHz blinds/awning remote protocol.

Ported from rtl_433 src/devices/elero.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

GFSK packet, 13 us/bit, 0x55 preamble, sync 0xa723a723 (only the first 31 bits are sync), IBM whitening, then
len cnt typ typ2 hop syst chl src(3) bwd(3) fwd(3) ndst dst(ndst) p1 p2 enc(8) crc(2) (CRC-16 poly 0x8005 init 0xffff).
The 8 byte command block is obfuscated (nibble substitution table and key subtractions).
Needs the ``minmax`` FSK pulse detector (-Y minmax) in rtl_433.
"""
from ..bit_util import crc16, ibm_whitening, u8
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

# nibble substitution table, from QuadCorei8085/elero_protocol's xor_decode.py
ELERO_NIBBLE_TABLE = (0x0a, 0x03, 0x01, 0x0c, 0x0d, 0x07, 0x0f, 0x06,
                      0x00, 0x08, 0x0b, 0x0e, 0x09, 0x02, 0x05, 0x04)


def elero_decode_command(msg):
    """decode the 8 byte obfuscated command block in place"""
    for i in range(8):
        nh = ELERO_NIBBLE_TABLE[(msg[i] >> 4) & 0xf]
        nl = ELERO_NIBBLE_TABLE[msg[i] & 0xf]
        msg[i] = (nh << 4) | nl

    key = 0xfe
    for i in range(2):
        ln = u8(msg[i] - key) & 0x0f
        hn = u8((msg[i] & 0xf0) - (key & 0xf0))
        msg[i] = hn | ln
        key = u8(key - 0x22)

    xor_b0 = msg[0]
    xor_b1 = msg[1]
    for i in range(0, 8, 2):
        msg[i] ^= xor_b0
        msg[i + 1] ^= xor_b1

    key = 0xba
    for i in range(2, 8):
        ln = u8(msg[i] - key) & 0x0f
        hn = u8((msg[i] & 0xf0) - (key & 0xf0))
        msg[i] = hn | ln
        key = u8(key - 0x22)


@device(key="elero", name="Elero bidirectional blinds/awning remote (Silent Gliss and others)",
        modulation=FSK_PULSE_PCM, short_width=13, long_width=13, reset_limit=4000,
        fields=["model", "id", "channel", "command", "counter", "mic"])
def elero_decode(decoder, bitbuffer):
    # sync word 0xa723a723, but only the first 31 bits are actually sync, the payload follows immediately
    sync = bytes([0xa7, 0x23, 0xa7, 0x23])
    sync_bits = 31

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    row = 0

    start_pos = bitbuffer.search(row, 0, sync, sync_bits)
    if start_pos == bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_EARLY
    start_pos += sync_bits

    avail_bits = bitbuffer.bits_per_row[row] - start_pos
    if avail_bits < 8:
        return DECODE_ABORT_LENGTH

    frame = bytearray(40)
    avail_bytes = avail_bits // 8
    if avail_bytes > len(frame):
        avail_bytes = len(frame)
    bitbuffer.extract_bytes(row, start_pos, frame, avail_bytes * 8)
    ibm_whitening(frame, avail_bytes)

    length = frame[0]
    total = length + 3  # len byte + length bytes + 2 byte crc
    if total > len(frame) or avail_bytes < total:
        return DECODE_ABORT_LENGTH  # truncated capture

    crc_calc = crc16(frame, total - 2, 0x8005, 0xffff)
    crc_recv = (frame[total - 2] << 8) | frame[total - 1]
    if crc_calc != crc_recv:
        return DECODE_FAIL_MIC

    ndst = frame[16]
    if 17 + ndst + 2 + 8 + 2 > total:
        return DECODE_FAIL_SANITY  # dst list doesn't fit the frame

    counter = frame[1]
    src = frame[7] << 16 | frame[8] << 8 | frame[9]
    channel_str = "".join("%02X" % frame[17 + i] for i in range(ndst))

    enc = bytearray(frame[17 + ndst + 2:17 + ndst + 2 + 8])
    elero_decode_command(enc)

    if enc[2] == 0x20:
        command_str = "Up"
    elif enc[2] == 0x10:
        command_str = "Stop"
    elif enc[2] == 0x40:
        command_str = "Down"
    else:
        command_str = "?"

    id_str = "%06X" % src

    data = data_make(
        "model", "", DATA_STRING, "Elero",
        "id", "ID", DATA_STRING, id_str,
        "channel", "Channel", DATA_STRING, channel_str,
        "command", "Command", DATA_STRING, command_str,
        "counter", "Counter", DATA_INT, counter,
        "mic", "Integrity", DATA_STRING, "CRC",
        None)
    decoder.output_data(data)
    return 1
