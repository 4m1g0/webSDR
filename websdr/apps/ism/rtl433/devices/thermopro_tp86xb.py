"""ThermoPro TempSpike XR TP862b / TP863b Wireless Dual-Probe Meat Thermometer.

Ported from rtl_433 src/devices/thermopro_tp86xb.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="thermopro_tp86xb",
        name="ThermoPro TempSpike XR TP862b / TP863b Wireless Dual-Probe Meat Thermometer",
        modulation=FSK_PULSE_PCM, short_width=104, long_width=104, reset_limit=2000,
        fields=["model", "id", "color", "is_docked", "temperature_int_C", "temperature_amb_C", "is_probe",
                "is_booster", "probe_batery", "booster_battery", "mic"])
def thermopro_tp86xb_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xd2, 0x55, 0x2d, 0xd4])

    b = bytearray(9)

    if bitbuffer.num_rows > 1:
        decoder.logf(1, "thermopro_tp86xb_decode", "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_FAIL_SANITY
    msg_len = bitbuffer.bits_per_row[0]
    if msg_len < 165:
        decoder.logf(1, "thermopro_tp86xb_decode", "Packet too short: %d bits", msg_len)
        return DECODE_ABORT_LENGTH
    if msg_len > 173:
        decoder.logf(1, "thermopro_tp86xb_decode", "Packet too long: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    if offset >= msg_len:
        decoder.log(1, "thermopro_tp86xb_decode", "Sync word not found")
        return DECODE_ABORT_EARLY

    offset += len(preamble_pattern) * 8
    payload_len = msg_len - offset
    if payload_len < 72:
        decoder.logf(1, "thermopro_tp86xb_decode", "Payload too short: %d bits", payload_len)
        return DECODE_ABORT_LENGTH

    bitbuffer.extract_bytes(0, offset, b, 9 * 8)

    # Validate Checksum format. Bytes 7 and 8 must not share common 1-bits.
    if (b[7] & b[8]) != 0:
        decoder.logf(2, "thermopro_tp86xb_decode", "Bytes 7 and 8 must not overlap. Actual: (%02x & %02x) = %02x",
                     b[7], b[8], b[7] & b[8])
        return DECODE_FAIL_MIC

    # Validate Checksum A: CRC-8 (Poly 0x07, Init 0x00, Final XOR 0xDB).
    calc_crc = crc8(b, 7, 0x07, 0x00) ^ 0xdb
    if calc_crc != b[7]:
        decoder.logf(2, "thermopro_tp86xb_decode", "Integrity check failed %02x vs %02x (calculated)", b[7], calc_crc)
        return DECODE_FAIL_MIC

    id_ = b[0]
    is_white = (b[1] & 0x10) >> 4
    is_docked = (b[1] & 0x40) >> 6
    internal_raw = ((b[2] << 4) | (b[3] >> 4)) & 0xFFFF  # Internal: 12 bits starting at byte 2
    ambient_raw = (((b[3] & 0x0f) << 8) | b[4]) & 0xFFFF  # Ambient: 12 bits starting at the middle of byte 3
    is_probe = int((b[6] & 0x0c) == 0x0c)
    is_booster = int((b[5] & 0xc0) == 0xc0)
    probe_battery = (b[6] & 0x30) >> 4
    booster_battery = b[6] & 0x03

    internal_c = f32((internal_raw - 500) * f32(0.1))
    ambient_c = f32((ambient_raw - 500) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "ThermoPro-TempSpikeXR",
        "id", "", DATA_FORMAT, "%02x", DATA_INT, id_,
        "color", "Color", DATA_STRING, "white" if is_white else "black",
        "is_docked", "Is Docked", DATA_COND, is_docked, DATA_INT, is_docked,
        "temperature_int_C", "Internal", DATA_FORMAT, "%.1f C", DATA_DOUBLE, internal_c,
        "temperature_amb_C", "Ambient", DATA_FORMAT, "%.1f C", DATA_DOUBLE, ambient_c,
        "is_probe", "Is Probe", DATA_COND, is_probe, DATA_INT, is_probe,
        "is_booster", "Is Booster", DATA_COND, is_booster, DATA_INT, is_booster,
        "probe_batery", "Probe Battery", DATA_COND, is_probe, DATA_INT, probe_battery,
        "booster_battery", "Booster Battery", DATA_COND, is_booster, DATA_INT, booster_battery,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
