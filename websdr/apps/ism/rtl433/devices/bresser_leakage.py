"""Bresser Water Leakage outdoor sensor, PN 7009975.

Ported from rtl_433 src/devices/bresser_leakage.c (GPL-2.0-or-later), Copyright (C) 2023 Matthias Prinke <m.prinke@arcor.de>.
"""
from ..bit_util import crc16
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

SENSOR_TYPE_LEAKAGE = 5


@device(key="bresser_leakage", name="Bresser water leakage", modulation=FSK_PULSE_PCM, short_width=124,
        long_width=124, reset_limit=25000,
        fields=["model", "id", "channel", "battery_ok", "alarm", "startup"])
def bresser_leakage_decode(decoder, bitbuffer):
    fn = "bresser_leakage_decode"
    preamble_pattern = bytes([0xaa, 0xaa, 0x2d, 0xd4])
    msg = bytearray(18)

    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < 160 or bitbuffer.bits_per_row[0] > 440:
        decoder.logf(2, fn, "bit_per_row %u out of range", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_EARLY  # Unrecognized data

    start_pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)

    if start_pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH
    start_pos += len(preamble_pattern) * 8
    length = bitbuffer.bits_per_row[0] - start_pos
    if length < len(msg) * 8:
        decoder.logf(2, fn, "%u too short", length)
        return DECODE_ABORT_LENGTH  # message too short

    bitbuffer.extract_bytes(0, start_pos, msg, len(msg) * 8)
    decoder.log_bitrow(2, fn, msg, len(msg) * 8, "")

    # CRC check
    crc_calculated = crc16(msg[2:], 5, 0x1021, 0x0000)
    crc_received = (msg[0] << 8) | msg[1]
    decoder.logf(2, fn, "CRC 0x%04X = 0x%04X", crc_calculated, crc_received)
    if crc_received != crc_calculated:
        decoder.logf(1, fn, "CRC check failed (0x%04X != 0x%04X)", crc_calculated, crc_received)
        return DECODE_FAIL_MIC

    sensor_id = (msg[2] << 24) | (msg[3] << 16) | (msg[4] << 8) | msg[5]
    s_type = msg[6] >> 4
    chan = msg[6] & 0x7
    battery_ok = (msg[7] & 0x30) != 0x00
    nstartup = (msg[6] & 0x08) >> 3
    alarm = (msg[7] & 0x80) >> 7
    no_alarm = (msg[7] & 0x40) >> 6

    # Sanity checks
    if s_type != SENSOR_TYPE_LEAKAGE or alarm == no_alarm or chan == 0:
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Bresser-Leakage",
        "id", "", DATA_FORMAT, "%08x", DATA_INT, sensor_id,
        "channel", "", DATA_INT, chan,
        "battery_ok", "Battery", DATA_INT, int(battery_ok),
        "alarm", "Alarm", DATA_INT, alarm,
        "startup", "Startup", DATA_COND, not nstartup, DATA_INT, int(not nstartup)))
    return 1
