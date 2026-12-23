"""Risco 2 way Agility protocol.

Ported from rtl_433 src/devices/risco_agility.c (GPL-2.0-or-later), Copyright (C) 2024 Bruno OCTAU (ProfBoc75).

Risco PIR RWX95PA Agility sensor, 433.92 MHz OOK with (differential) Manchester coding. Two message types are known:
16 bytes (0xFF60, decoded here) and 33 bytes (0xFEF8, not decoded). Preamble/sync word 0x555a, CRC-16 poly 0x8005 init
0x8181.
"""
from ..bit_util import crc16, reflect_bytes
from ..bitbuffer import BitBuffer
from ..constants import (DATA_COND, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def gray_decode(n):
    p = n
    n >>= 1
    while n:
        p ^= n
        n >>= 1
    return p


@device(key="risco_agility", name="Risco 2 Way Agility protocol, Risco PIR/PET Sensor RWX95P", modulation=OOK_PULSE_PCM,
        short_width=175, long_width=175, reset_limit=1000,
        fields=["model", "id", "counter", "tamper", "motion", "battery_ok", "mic"])
def risco_agility_decode(decoder, bitbuffer):
    fn = "risco_agility_decode"
    decoded = BitBuffer()
    preamble_pattern = bytes([0x55, 0x5a])
    len_msg = 16  # default for sensor message, could be 33 bytes for other Agility message not yet decoded

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    if pos >= bitbuffer.bits_per_row[0]:
        decoder.logf(1, fn, "Preamble not found")
        return DECODE_ABORT_EARLY

    decoder.log_bitrow(1, fn, bitbuffer.bb[0], bitbuffer.bits_per_row[0], "MSG")

    bitbuffer.differential_manchester_decode(0, pos + len(preamble_pattern) * 8, decoded, len_msg * 8)

    decoder.log_bitrow(1, fn, decoded.bb[0], decoded.bits_per_row[0], "DMC")

    # check msg length
    if decoded.bits_per_row[0] < len_msg * 8:
        decoder.logf(1, fn, "Too short")
        return DECODE_ABORT_LENGTH

    b = decoded.bb[0]

    # verify checksum
    if crc16(b, len_msg, 0x8005, 0x8181):
        decoder.logf(1, fn, "crc error")
        return DECODE_FAIL_MIC  # crc mismatch

    # expected 0xFF60 short message, 0xFEF8 message not yet decoded properly
    message_type = (b[0] << 8) | b[1]
    if message_type != 0xFF60:
        decoder.logf(1, fn, "Wrong message type %04x", message_type)
        return DECODE_ABORT_LENGTH

    # ID is probably not well decoded as bit not reverse and not Gray decoded
    id_ = (b[6] << 16) | (b[7] << 8) | b[8]

    reflect_bytes(b, 16)

    # Alarm state, 0x4 = Tampered, 0x6 = Tampered_motion, 0x2 = Motion, 0x0 = Clear, not detection.
    state = gray_decode(b[12] & 0xF)
    tamper = (state & 0x4) >> 2
    motion = (state & 0x2) >> 1
    low_batt = (gray_decode((b[12] & 0xF0) >> 4) & 0x8) >> 3
    counter_raw = (b[5] << 8) | b[4]
    counter = gray_decode(counter_raw)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Risco-RWX95P",
        "id", "", DATA_INT, id_,
        "counter", "Counter", DATA_INT, counter,
        "tamper", "Tamper", DATA_COND, tamper, DATA_INT, 1,
        "motion", "Motion", DATA_COND, motion, DATA_INT, 1,
        "battery_ok", "Battery_OK", DATA_INT, int(not low_batt),
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
