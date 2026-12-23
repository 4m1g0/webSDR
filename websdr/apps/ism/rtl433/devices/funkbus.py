"""Funkbus / Instafunk (Berker, Gira, Jung and many more, developed by Insta GmbH).

Ported from rtl_433 src/devices/funkbus.c (GPL-2.0-or-later), Copyright (C) 2021 Markus Sattler.

433.42 MHz, differential Manchester biphase-mark, 48 bits LSB first. Data layout ``TS II II IF FA AX``
(type, subtype, 20 bit serial number, flags, command, group, action, repeat, longpress, parity, 4 bit LFSR check).
"""
from ..bit_util import parity8, reflect4, xor_bytes
from ..bitbuffer import bitrow_get_bit
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_DMC)
from ..output import data_make
from ..registry import device


def get_bits_reflect(bitrow, start, length):
    end = start + length - 1
    result = 0
    mask = 1
    while start <= end:
        if bitrow_get_bit(bitrow, start) != 0:
            result |= mask
        start += 1
        mask <<= 1
    return result


def calc_checksum(bitrow, length):
    full_bytes = length // 8
    bits_left = length % 8

    xor_byte = xor_bytes(bitrow, full_bytes) & 0xFF
    # Mask out all unused lower bits from the last (partial) byte
    mask = (0xff << (8 - bits_left)) & 0xFF
    xor_byte ^= bitrow[full_bytes] & mask

    xor_nibble = ((xor_byte & 0xF0) >> 4) ^ (xor_byte & 0x0F)

    result = 0
    if xor_nibble & 0x8:
        result ^= 0x8C
    if xor_nibble & 0x4:
        result ^= 0x32
    if xor_nibble & 0x2:
        result ^= 0xC8
    if xor_nibble & 0x01:
        result ^= 0x23

    result = result & 0xF
    result |= parity8(xor_byte) << 4

    return result


@device(key="funkbus_remote", name="Funkbus / Instafunk (Berker, Gira, Jung)", modulation=OOK_PULSE_DMC,
        short_width=500, long_width=1000, reset_limit=2000, gap_limit=1500, sync_width=4000, tolerance=300,
        fields=["model", "id", "battery_ok", "command", "group", "action", "repeat", "longpress", "mic"])
def funkbus_decode(decoder, bitbuffer):
    events = 0

    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] < 48:
            return DECODE_ABORT_LENGTH

        b = bitbuffer.bb[row]

        typ = get_bits_reflect(b, 0, 4)
        subtyp = get_bits_reflect(b, 4, 4)

        # only handle packet typ for remotes
        if typ != 0x4 or subtyp != 0x3:
            return DECODE_ABORT_EARLY

        sn = get_bits_reflect(b, 8, 20)
        bat = get_bits_reflect(b, 30, 1)  # 1 == battery low
        command = get_bits_reflect(b, 33, 3)  # button on the remote
        group = get_bits_reflect(b, 36, 2)  # remote channel group 0-2 (A-C) are switches, 3 == light scene
        action = get_bits_reflect(b, 39, 2)  # STOP, OFF, ON, SCENE
        repeat = get_bits_reflect(b, 41, 1)  # 1 == not first send of packet
        longpress = get_bits_reflect(b, 42, 1)  # longpress of button for (dim up/down, scene learning)
        parity = get_bits_reflect(b, 43, 1)  # parity over all bits before
        check = get_bits_reflect(b, 44, 4)  # lfsr with 8bit mask 0x8C shifted left by 2 each bit

        checksum = calc_checksum(b, 43)
        if check != reflect4(checksum & 0xF) or parity != (checksum >> 4):
            return DECODE_FAIL_MIC

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Funkbus-Remote",
            "id", "Serial number", DATA_INT, sn,
            "battery_ok", "Battery", DATA_INT, 0 if bat else 1,
            "command", "Switch", DATA_INT, command,
            "group", "Group", DATA_INT, group,
            "action", "Action", DATA_INT, action,
            "repeat", "Repeat", DATA_INT, repeat,
            "longpress", "Longpress", DATA_INT, longpress,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        events += 1

    return events
