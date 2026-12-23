"""Watts WFHT-RF Thermostat.

Ported from rtl_433 src/devices/watts_thermostat.c (GPL-2.0-or-later), Copyright (C) 2022 Ådne Hovda
<aadne@hovda.no>, based on protocol decoding by Christian W. Zuckschwerdt <zany@triq.net> and Ådne Hovda.
"""
from ..bit_util import add_bytes, f32, reflect_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

WATTSTHERMO_BITLEN = 54
WATTSTHERMO_PREAMBLE_BITLEN = 8
WATTSTHERMO_ID_BITLEN = 16
WATTSTHERMO_FLAGS_BITLEN = 4
WATTSTHERMO_TEMPERATURE_BITLEN = 9
WATTSTHERMO_SETPOINT_BITLEN = 9
WATTSTHERMO_CHKSUM_BITLEN = 8

WF_PAIRING = 1


@device(key="watts_thermostat", name="Watts WFHT-RF Thermostat", modulation=OOK_PULSE_PWM, short_width=260,
        long_width=600, sync_width=6000, reset_limit=900,
        fields=["model", "id", "pairing", "temperature_C", "setpoint_C", "flags", "mic"])
def watts_thermostat_decode(decoder, bitbuffer):
    preamble_pattern = 0xa5  # inverted, raw value is 0x5a

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    bitbuffer.invert()

    row_len = bitbuffer.bits_per_row[0]
    if row_len < WATTSTHERMO_BITLEN:
        decoder.log(2, "watts_thermostat_decode", "Message too short")
        return DECODE_ABORT_LENGTH
    if row_len > WATTSTHERMO_BITLEN:
        decoder.log(2, "watts_thermostat_decode", "Message too long")
        return DECODE_ABORT_LENGTH

    preamble = bytearray(1)
    bitbuffer.extract_bytes(0, 0, preamble, WATTSTHERMO_PREAMBLE_BITLEN)
    if preamble[0] != preamble_pattern:
        decoder.log(2, "watts_thermostat_decode", "Preamble not found")
        return DECODE_ABORT_EARLY
    bitpos = WATTSTHERMO_PREAMBLE_BITLEN

    id_raw = bytearray(2)
    bitbuffer.extract_bytes(0, bitpos, id_raw, WATTSTHERMO_ID_BITLEN)
    reflect_bytes(id_raw, 2)
    id_ = (id_raw[1] << 8) | id_raw[0]
    bitpos += WATTSTHERMO_ID_BITLEN

    flags = bytearray(1)
    bitbuffer.extract_bytes(0, bitpos, flags, WATTSTHERMO_FLAGS_BITLEN)
    reflect_bytes(flags, 1)
    pairing = flags[0] & WF_PAIRING
    bitpos += WATTSTHERMO_FLAGS_BITLEN

    temp_raw = bytearray(2)
    bitbuffer.extract_bytes(0, bitpos, temp_raw, WATTSTHERMO_TEMPERATURE_BITLEN)
    reflect_bytes(temp_raw, 2)
    temp = (temp_raw[1] << 8) | temp_raw[0]
    bitpos += WATTSTHERMO_TEMPERATURE_BITLEN

    setp_raw = bytearray(2)
    bitbuffer.extract_bytes(0, bitpos, setp_raw, WATTSTHERMO_SETPOINT_BITLEN)
    reflect_bytes(setp_raw, 2)
    setp = (setp_raw[1] << 8) | setp_raw[0]
    bitpos += WATTSTHERMO_SETPOINT_BITLEN

    chksum = (add_bytes(id_raw, 2) + add_bytes(flags, 1) + add_bytes(temp_raw, 2) + add_bytes(setp_raw, 2)) & 0xFF

    chk = bytearray(1)
    bitbuffer.extract_bytes(0, bitpos, chk, WATTSTHERMO_CHKSUM_BITLEN)
    reflect_bytes(chk, 1)
    if chk[0] != chksum:
        decoder.log_bitbuffer(1, "watts_thermostat_decode", bitbuffer, "Checksum fail")
        return DECODE_FAIL_MIC

    if id_ == 0 and flags[0] == 0 and temp == 0 and setp == 0 and chk[0] == 0:
        decoder.log(2, "watts_thermostat_decode", "Rejecting false positive")
        return DECODE_ABORT_EARLY

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Watts-WFHTRF",
        "id", "ID", DATA_INT, id_,
        "pairing", "Pairing", DATA_INT, pairing,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, f32(temp * f32(0.1)),
        "setpoint_C", "Setpoint", DATA_FORMAT, "%.1f C", DATA_DOUBLE, f32(setp * f32(0.1)),
        "flags", "Flags", DATA_INT, flags[0],
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
