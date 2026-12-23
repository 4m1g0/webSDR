"""ThermoPro TP828B (2 probes) and TP829B (4 probes) meat thermometers.

Ported from rtl_433 src/devices/thermopro_tp82xb.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, lfsr_digest8
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

_F01 = f32(0.1)


def _temp(raw):
    return f32((raw - 500) * _F01)


@device(key="thermopro_tp828b",
        name="ThermoPro Meat Thermometers, TP828B 2 probes with Temp, BBQ Target LO and HI",
        modulation=FSK_PULSE_PCM, short_width=102, long_width=102, reset_limit=1500,
        priority=10,  # let decode first the tp829b as the message is shorter
        fields=["model", "id", "display_u", "temperature_1_C", "temperature_1_LO_C", "temperature_1_HI_C",
                "temperature_2_C", "temperature_2_LO_C", "temperature_2_HI_C", "flags", "mic"])
def thermopro_tp828b_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0x55, 0x2d, 0xd4])  # 0xd2, removed to increase success
    # Message len is 9 byte for tp829b and 12 byte for tp828b
    b = bytearray(12)

    if bitbuffer.num_rows > 1:
        decoder.logf(1, "thermopro_tp828b_decode", "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_FAIL_SANITY
    msg_len = bitbuffer.bits_per_row[0]

    if msg_len > 280:
        decoder.logf(1, "thermopro_tp828b_decode", "Packet too long: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)

    if offset >= msg_len:
        decoder.log(1, "thermopro_tp828b_decode", "Sync word not found")
        return DECODE_ABORT_EARLY

    if (msg_len - offset) < 96:
        decoder.logf(1, "thermopro_tp828b_decode", "Packet too short: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    offset += len(preamble_pattern) * 8
    bitbuffer.extract_bytes(0, offset, b, 12 * 8)

    b_reflect = bytearray(11)
    for p in range(10, -1, -1):
        b_reflect[10 - p] = b[p]
    checksum = lfsr_digest8(b_reflect, 11, 0x98, 0x16) ^ 0xac
    if checksum != b[11]:
        decoder.logf(1, "thermopro_tp828b_decode", "Checksum error, calculated %x, expected %x", checksum, b[11])
        return DECODE_FAIL_MIC

    decoder.log_bitrow(2, "thermopro_tp828b_decode", b, 96, "MSG")

    id_ = b[0]
    display_u = (b[1] & 0xF0) >> 4
    flags = b[1] & 0xF
    p1_raw = (b[2] << 4) | ((b[3] & 0xF0) >> 4)
    p1_lo_raw = ((b[3] & 0x0F) << 8) | b[4]
    p1_hi_raw = (b[5] << 4) | ((b[6] & 0xF0) >> 4)
    p2_raw = ((b[6] & 0x0F) << 8) | b[7]
    p2_lo_raw = (b[8] << 4) | ((b[9] & 0xF0) >> 4)
    p2_hi_raw = ((b[9] & 0x0F) << 8) | b[10]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "ThermoPro-TP828b",
        "id", "", DATA_FORMAT, "%02x", DATA_INT, id_,
        "display_u", "Display Unit", DATA_COND, display_u == 0x2, DATA_STRING, "Fahrenheit",
        "display_u", "Display Unit", DATA_COND, display_u == 0x0, DATA_STRING, "Celsius",
        "temperature_1_C", "Temperature 1", DATA_COND, p1_raw != 0xedd, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
        _temp(p1_raw),  # if 0xedd then no probe
        "temperature_1_LO_C", "Temperature 1 LO", DATA_COND, p1_lo_raw != 0xeaa, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
        _temp(p1_lo_raw),  # if 0xeaa then no LO
        "temperature_1_HI_C", "Temperature 1 HI", DATA_FORMAT, "%.1f C", DATA_DOUBLE, _temp(p1_hi_raw),
        "temperature_2_C", "Temperature 2", DATA_COND, p2_raw != 0xedd, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
        _temp(p2_raw),
        "temperature_2_LO_C", "Temperature 2 LO", DATA_COND, p2_lo_raw != 0xeaa, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
        _temp(p2_lo_raw),
        "temperature_2_HI_C", "Temperature 2 HI", DATA_FORMAT, "%.1f C", DATA_DOUBLE, _temp(p2_hi_raw),
        "flags", "Flags", DATA_FORMAT, "%01x", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


@device(key="thermopro_tp829b", name="ThermoPro Meat Thermometers, TP829B 4 probes with temp only",
        modulation=FSK_PULSE_PCM, short_width=102, long_width=102, reset_limit=1500,
        fields=["model", "id", "display_u", "temperature_1_C", "temperature_2_C", "temperature_3_C",
                "temperature_4_C", "flags", "mic"])
def thermopro_tp829b_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0x55, 0x2d, 0xd4])  # 0xd2, removed to increase success

    b = bytearray(9)

    if bitbuffer.num_rows > 1:
        decoder.logf(1, "thermopro_tp829b_decode", "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_FAIL_SANITY
    msg_len = bitbuffer.bits_per_row[0]

    if msg_len > 260:
        decoder.logf(1, "thermopro_tp829b_decode", "Packet too long: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)

    if offset >= msg_len:
        decoder.log(1, "thermopro_tp829b_decode", "Sync word not found")
        return DECODE_ABORT_EARLY

    if (msg_len - offset) < 96:
        decoder.logf(1, "thermopro_tp829b_decode", "Packet too short: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    offset += len(preamble_pattern) * 8
    bitbuffer.extract_bytes(0, offset, b, 9 * 8)

    # exclude conflict with ThermoPro TX-7B when byte position 5, 6 & 7 = 0xaa55aa and checksum = 0x00, issue #3306
    if b[5] == 0xaa and b[6] == 0x55 and b[7] == 0xaa and b[8] == 0:
        decoder.log(1, "thermopro_tp829b_decode", "Not a TP829B sensor but TX7B")
        return DECODE_ABORT_EARLY

    # checksum is a Galois bit reflect and byte reflect, gen 0x98, key 0x55, final XOR 0x00
    b_reflect = bytearray(8)
    for p in range(7, -1, -1):
        b_reflect[7 - p] = b[p]
    checksum = lfsr_digest8(b_reflect, 8, 0x98, 0x55)
    if checksum != b[8]:
        decoder.logf(1, "thermopro_tp829b_decode", "Checksum error, calculated %x, expected %x", checksum, b[8])
        return DECODE_FAIL_MIC

    decoder.log_bitrow(2, "thermopro_tp829b_decode", b, 72, "MSG")

    id_ = b[0]
    display_u = (b[1] & 0xF0) >> 4
    flags = b[1] & 0xF
    p1_raw = (b[2] << 4) | ((b[3] & 0xF0) >> 4)
    p2_raw = ((b[3] & 0x0F) << 8) | b[4]
    p3_raw = (b[5] << 4) | ((b[6] & 0xF0) >> 4)
    p4_raw = ((b[6] & 0x0F) << 8) | b[7]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "ThermoPro-TP829b",
        "id", "", DATA_FORMAT, "%02x", DATA_INT, id_,
        "display_u", "Display Unit", DATA_COND, display_u == 0x2, DATA_STRING, "Fahrenheit",
        "display_u", "Display Unit", DATA_COND, display_u == 0x0, DATA_STRING, "Celsius",
        "temperature_1_C", "Temperature 1", DATA_COND, p1_raw != 0xedd, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
        _temp(p1_raw),
        "temperature_2_C", "Temperature 2", DATA_COND, p2_raw != 0xedd, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
        _temp(p2_raw),
        "temperature_3_C", "Temperature 3", DATA_COND, p3_raw != 0xedd, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
        _temp(p3_raw),
        "temperature_4_C", "Temperature 4", DATA_COND, p4_raw != 0xedd, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
        _temp(p4_raw),
        "flags", "Flags", DATA_FORMAT, "%01x", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
