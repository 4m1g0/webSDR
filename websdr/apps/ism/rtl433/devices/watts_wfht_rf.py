"""Watts WFHT-LCD-RF wireless underfloor heating thermostat.

Ported from rtl_433 src/devices/watts_wfht_rf.c (GPL-2.0-or-later), Copyright (C) 2026 Steven Bontius.
"""
from ..bit_util import crc8, crc16, f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="watts_wfht_rf", name="Watts WFHT-RF / WFHC-MASTERH&C-RF underfloor heating thermostat",
        modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=460, long_width=0, reset_limit=900,
        fields=["model", "id", "mode", "pairing", "temperature_C", "setpoint_C", "call_for_heat", "mic"])
def watts_wfht_rf_decode(decoder, bitbuffer):
    fn = "watts_wfht_rf_decode"
    sync_pattern = bytes([0xD3, 0x91, 0xD3, 0x91])

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[0] < 32 + 128:
        return DECODE_ABORT_LENGTH

    offset = bitbuffer.search(0, 0, sync_pattern, 32)
    offset += 32
    if offset + 128 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY

    b = bytearray(16)
    bitbuffer.extract_bytes(0, offset, b, 128)

    if b[0] != 0x0D:
        decoder.logf(2, fn, "length byte mismatch: got 0x%02X, expected 0x0D", b[0])
        return DECODE_ABORT_EARLY

    if b[1] != 0xFF or b[2] != 0xFF or b[3] != 0xFE:
        decoder.logf(2, fn, "protocol header mismatch: %02X %02X %02X", b[1], b[2], b[3])
        return DECODE_ABORT_EARLY

    if b[4] & 0xFC:
        decoder.logf(2, fn, "reserved bits set in mode byte: 0x%02X", b[4])
        return DECODE_FAIL_SANITY

    if not b[5] and not b[6] and not b[7]:
        decoder.logf(2, fn, "all-zero device id, rejecting")
        return DECODE_FAIL_SANITY

    crc8_calc = (crc8(b, 12, 0xE6, 0x00) ^ 0xBE ^ b[12]) & 0xFF
    if crc8_calc != b[13]:
        decoder.logf(2, fn, "CRC-8 fail: calc=0x%02X recv=0x%02X (byte20=0x%02X)", crc8_calc, b[13], b[12])
        return DECODE_FAIL_MIC

    crc16_calc = crc16(b, 14, 0x8005, 0xFFFF)
    crc16_recv = (b[14] << 8) | b[15]
    if crc16_calc != crc16_recv:
        decoder.logf(2, fn, "CRC-16 fail: calc=0x%04X recv=0x%04X", crc16_calc, crc16_recv)
        return DECODE_FAIL_MIC

    id_str = "%02X:%02X:%02X" % (b[5], b[6], b[7])

    mode = "heat" if (b[4] & 0x02) else "cool"
    pairing = "true" if (b[4] & 0x01) else "false"

    call_for_heat = 100 if b[12] == 0x64 else 0

    temp_raw = s16((b[8] << 8) | b[9])
    setpoint_raw = s16((b[10] << 8) | b[11])
    temperature_c = f32(temp_raw / 10.0)
    setpoint_c = f32(setpoint_raw / 10.0)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Watts-WFHTLCDRF",
        "id", "ID", DATA_STRING, id_str,
        "mode", "Mode", DATA_STRING, mode,
        "pairing", "Pairing", DATA_STRING, pairing,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature_c,
        "setpoint_C", "Setpoint", DATA_FORMAT, "%.1f C", DATA_DOUBLE, setpoint_c,
        "call_for_heat", "Call for heat", DATA_FORMAT, "%d %%", DATA_INT, call_for_heat,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
