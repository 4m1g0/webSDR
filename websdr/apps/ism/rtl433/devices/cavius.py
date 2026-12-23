"""Cavius smoke, heat and water detector, and Cavius door/window sensor.

Ported from rtl_433 src/devices/cavius.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

The alarm units use HopeRF RF69 chips on 869.67 MHz, FSK, 4800 bps, sync word 'Cavi', Manchester coded payload of
11 bytes: NNNNMMCSSSS (network id, message, CRC-8, sender id).
"""
from ..bit_util import crc8, crc8le
from ..bitbuffer import BitBuffer
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

CAVIUS_PAIRING = 0x80
CAVIUS_TEST = 0x40
CAVIUS_ALARM = 0x20
CAVIUS_WARNING = 0x10
CAVIUS_BATTLOW = 0x08
CAVIUS_MUTE = 0x04
CAVIUS_UNKNOWN2 = 0x02
CAVIUS_UNKNOWN1 = 0x01


@device(key="cavius", name="Cavius smoke, heat and water detector", modulation=FSK_PULSE_PCM, short_width=206,
        long_width=206, sync_width=2700, gap_limit=1000, reset_limit=1000,
        fields=["model", "id", "battery_ok", "net_id", "message", "text", "mic"])
def cavius_decode(decoder, bitbuffer):
    preamble = bytes([0x43, 0x61, 0x76, 0x69])

    # Find the sync
    bit_offset = bitbuffer.search(0, 0, preamble, len(preamble) * 8)
    if bit_offset + 22 * 8 >= bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        return DECODE_ABORT_EARLY

    bit_offset += len(preamble) * 8  # skip sync

    databits = BitBuffer()
    bitbuffer.manchester_decode(0, bit_offset, databits, 11 * 8)
    databits.invert()

    # we require 11 bytes
    if databits.bits_per_row[0] < 11 * 8:
        return DECODE_FAIL_SANITY  # manchester_decode fail

    b = databits.bb[0]
    crc = crc8le(b, 7, 0x31, 0x0)
    if crc != 0:
        return DECODE_FAIL_MIC  # invalid CRC

    net_id = (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]
    sender_id = (b[7] << 24) | (b[8] << 16) | (b[9] << 8) | b[10]
    batt_low = (b[4] & CAVIUS_BATTLOW) != 0
    message = b[4] & ~CAVIUS_BATTLOW & 0xFF  # exclude batt_low bit

    text = "Battery low" if batt_low else "Unknown"
    if message == CAVIUS_ALARM:
        text = "Fire alarm"
    elif message == CAVIUS_MUTE:
        text = "Alarm muted"
    elif message == CAVIUS_PAIRING:
        text = "Pairing"
    elif message == CAVIUS_TEST:
        text = "Test alarm"
    elif message == CAVIUS_WARNING:
        text = "Warning/Water detected"

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Cavius-Security",
        "id", "Device ID", DATA_INT, sender_id,
        "battery_ok", "Battery", DATA_INT, int(not batt_low),
        "net_id", "Net ID", DATA_INT, net_id,
        "message", "Message", DATA_INT, message,
        "text", "Description", DATA_STRING, text,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="cavius_door", name="Cavius Door/Window sensor (-f 868.7M)", modulation=FSK_PULSE_PCM, short_width=415,
        long_width=415, reset_limit=3000, fields=["model", "id", "state", "counter", "mic"])
def cavius_door_decode(decoder, bitbuffer):
    preamble = bytes([0xaa, 0xaa, 0xaa, 0xd3, 0x15, 0x27])

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    row = 0
    row_len = bitbuffer.bits_per_row[row]

    bit_offset = bitbuffer.search(row, 0, preamble, len(preamble) * 8)
    if bit_offset >= row_len:
        return DECODE_ABORT_EARLY
    bit_offset += len(preamble) * 8

    # 9 bytes follow: 1 counter, 6 device ID, 1 state, 1 CRC-8.
    if bit_offset + 9 * 8 > row_len:
        return DECODE_ABORT_LENGTH

    b = bytearray(9)
    bitbuffer.extract_bytes(row, bit_offset, b, 9 * 8)

    if crc8(b, 8, 0x07, 0x00) != b[8]:
        return DECODE_FAIL_MIC

    if b[7] == 0x25:
        state = "open"
    elif b[7] == 0x24:
        state = "closed"
    else:
        return DECODE_FAIL_SANITY

    id_str = "%02x%02x%02x%02x%02x%02x" % (b[1], b[2], b[3], b[4], b[5], b[6])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Cavius-Door",
        "id", "", DATA_STRING, id_str,
        "state", "", DATA_STRING, state,
        "counter", "", DATA_INT, b[0],
        "mic", "", DATA_STRING, "CRC"))
    return 1
