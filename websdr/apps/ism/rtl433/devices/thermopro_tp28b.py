"""ThermoPro TP28b Super Long Range Wireless Meat Thermometer for Smoker BBQ Grill.

Ported from rtl_433 src/devices/thermopro_tp28b.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import add_bytes, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def bcd2float(lo, hi):
    """Convert BCD encoded temp to float (all operations in single precision like C ``float``)."""
    a = f32(((hi & 0xF0) >> 4) * f32(100.0))
    b = f32((hi & 0x0F) * f32(10.0))
    c = f32(((lo & 0xF0) >> 4) * f32(1.0))
    d = f32((lo & 0x0F) * f32(0.1))
    return f32(f32(f32(a + b) + c) + d)


@device(key="thermopro_tp28b", name="ThermoPro TP28b Super Long Range Wireless Meat Thermometer for Smoker BBQ Grill",
        modulation=FSK_PULSE_PCM, short_width=105, long_width=105, reset_limit=5500,
        fields=["model", "id", "temperature_1_C", "alarm_high_1_C", "alarm_low_1_C", "temperature_2_C",
                "alarm_high_2_C", "alarm_low_2_C", "flags", "mic"])
def thermopro_tp28b_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xd2, 0xaa, 0x2d, 0xd4])

    b = bytearray(18)

    if bitbuffer.num_rows > 1:
        decoder.logf(1, "thermopro_tp28b_decode", "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_FAIL_SANITY
    msg_len = bitbuffer.bits_per_row[0]
    if msg_len < 240:
        decoder.logf(1, "thermopro_tp28b_decode", "Packet too short: %d bits", msg_len)
        return DECODE_ABORT_LENGTH
    if msg_len > 451:
        decoder.logf(1, "thermopro_tp28b_decode", "Packet too long: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)

    if offset >= msg_len:
        decoder.log(1, "thermopro_tp28b_decode", "Sync word not found")
        return DECODE_ABORT_EARLY

    offset += len(preamble_pattern) * 8
    bitbuffer.extract_bytes(0, offset, b, 18 * 8)

    sum_ = (add_bytes(b, 16) & 0xff) - b[16]
    if sum_:
        decoder.log_bitrow(1, "thermopro_tp28b_decode", b, len(b) * 8, "Checksum error")
        return DECODE_FAIL_MIC

    decoder.log_bitrow(2, "thermopro_tp28b_decode", b, bitbuffer.bits_per_row[0] - offset, "")

    id_ = (b[15] | (b[14] << 8)) & 0xFFFF
    flags = (b[13] | (b[12] << 8)) & 0xFFFF
    p1_temp = bcd2float(b[0], b[1])
    p1_set_hi = bcd2float(b[2], b[3])
    p1_set_lo = bcd2float(b[4], b[5])
    p2_temp = bcd2float(b[6], b[7])
    p2_set_hi = bcd2float(b[8], b[9])
    p2_set_lo = bcd2float(b[10], b[11])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "ThermoPro-TP28b",
        "id", "", DATA_FORMAT, "%04x", DATA_INT, id_,
        "temperature_1_C", "Temperature 1", DATA_FORMAT, "%.1f C", DATA_DOUBLE, p1_temp,
        "alarm_high_1_C", "Temperature 1 alarm high", DATA_FORMAT, "%.1f C", DATA_DOUBLE, p1_set_hi,
        "alarm_low_1_C", "Temperature 1 alarm low", DATA_FORMAT, "%.1f C", DATA_DOUBLE, p1_set_lo,
        "temperature_2_C", "Temperature 2", DATA_FORMAT, "%.1f C", DATA_DOUBLE, p2_temp,
        "alarm_high_2_C", "Temperature 2 alarm high", DATA_FORMAT, "%.1f C", DATA_DOUBLE, p2_set_hi,
        "alarm_low_2_C", "Temperature 2 alarm low", DATA_FORMAT, "%.1f C", DATA_DOUBLE, p2_set_lo,
        "flags", "Status flags", DATA_FORMAT, "%04x", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
