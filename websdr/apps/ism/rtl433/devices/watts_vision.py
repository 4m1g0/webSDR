"""Watts Vision thermostat (CC110L-based FSK protocol).

Ported from rtl_433 src/devices/watts_vision.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson
<banan@ludd.ltu.se>.
"""
from ..bit_util import crc16, crc16lsb, f32
from ..constants import (DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         FSK_PULSE_PCM)
from ..output import data_dbl, data_int, data_make, data_str
from ..registry import device

WATTS_VISION_MARKER = 0xc6
WATTS_VISION_TYPE_SHORT = 0x14
WATTS_VISION_TYPE_LONG = 0x22

WATTS_VISION_TEMP_UNAVAILABLE = 0x084c


def watts_vision_setpoint_mode_str(mode):
    return {
        0x00: "Comfort",
        0x01: "Off",
        0x02: "Anti-freeze",
        0x03: "Reduced/ECO",
        0x04: "Boost/Timer",
        0x08: "Auto (Comfort phase)",
        0x0b: "Auto (Reduced phase)",
        0x10: "Manual/Temporary",
    }.get(mode, "unknown")


def watts_vision_sensor_mode_str(sensor_flags):
    return ("Amb", "FLR", "FLL", "Air")[sensor_flags & 0x3]


def _tenths(raw):
    return f32(raw / 10.0)  # raw / 10.0f


@device(key="watts_vision", name="Watts Vision thermostat (-f 868.3M)", modulation=FSK_PULSE_PCM, short_width=26,
        long_width=26, reset_limit=1000,
        fields=["model", "id", "dest", "msg_type", "association_id", "state_raw", "flags_raw", "temperature_F",
                "temperature_2_F", "mode_setpoint_F", "setpoint_mode", "setpoint_min_C", "setpoint_max_C",
                "sensor_mode", "sensor_flags_raw", "floor_limit_1_F", "floor_limit_2_F", "diagnostic_code",
                "diagnostic_flags", "report_flags_0", "report_flags_1", "report_flags_2", "mic"])
def watts_vision_decode(decoder, bitbuffer):
    fn = "watts_vision_decode"
    preamble_pattern = bytes([0xaa, 0xd3, 0x91, 0xd3, 0x91])

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    row = 0
    row_len = bitbuffer.bits_per_row[row]

    bitpos = bitbuffer.search(row, 0, preamble_pattern, len(preamble_pattern) * 8)
    if bitpos >= row_len:
        return DECODE_ABORT_EARLY
    bitpos += len(preamble_pattern) * 8

    if bitpos + 8 > row_len:
        decoder.log(2, fn, "Truncated before length byte")
        return DECODE_ABORT_LENGTH

    lenb = bytearray(1)
    bitbuffer.extract_bytes(row, bitpos, lenb, 8)
    length = lenb[0]
    if length != WATTS_VISION_TYPE_SHORT and length != WATTS_VISION_TYPE_LONG:
        decoder.logf(2, fn, "Unsupported length byte: 0x%02x", length)
        return DECODE_ABORT_EARLY

    total_bits = (length + 3) * 8
    if bitpos + total_bits > row_len:
        decoder.logf(2, fn, "Message too short (%d bits, need %d)", row_len - bitpos, total_bits)
        return DECODE_ABORT_LENGTH

    b = bytearray(40)
    bitbuffer.extract_bytes(row, bitpos, b, total_bits)

    crc_mdb_calc = crc16lsb(b[1:], length - 2, 0xa001, 0xffff)
    crc_mdb = (b[length] << 8) | b[length - 1]
    if crc_mdb_calc != crc_mdb:
        decoder.log(2, fn, "CRC_MDB fail")
        return DECODE_FAIL_MIC

    crc_cms_calc = crc16(b, length + 1, 0x8005, 0xffff)
    crc_cms = (b[length + 1] << 8) | b[length + 2]
    if crc_cms_calc != crc_cms:
        decoder.log(2, fn, "CRC_CMS fail")
        return DECODE_FAIL_MIC

    if b[5] != WATTS_VISION_MARKER:
        decoder.logf(2, fn, "unexpected marker byte: %02x", b[5])
        return DECODE_FAIL_SANITY

    id_ = (b[1] << 24) | (b[2] << 16) | (b[3] << 8) | b[4]
    dest = (b[6] << 24) | (b[7] << 16) | (b[8] << 8) | b[9]
    id_str = "%08x" % id_
    dest_str = "%08x" % dest

    msg_type = "command" if length == WATTS_VISION_TYPE_SHORT else "status"

    data = data_make(
        "model", "", DATA_STRING, "Watts-Vision",
        "id", "", DATA_STRING, id_str,
        "dest", "", DATA_STRING, dest_str,
        "msg_type", "", DATA_STRING, msg_type)

    records_len = length - 11
    pos = 0
    while pos < records_len:
        tag = b[10 + pos]
        if tag == 0x00:
            break
        value_len = (tag >> 6) + 1
        if pos + 1 + value_len > records_len:
            decoder.logf(2, fn, "record tag %02x overruns records", tag)
            break
        val = b[10 + pos + 1:10 + pos + 1 + 4]  # C reads up to 4 bytes from the buffer
        val += bytes(4 - len(val))

        if tag == 0x03:
            data = data_int(data, "association_id", "", None, val[0])
        elif tag == 0xdf:
            state_str = "%02x%02x%02x%02x" % (val[0], val[1], val[2], val[3])
            data = data_str(data, "state_raw", "", None, state_str)
        elif tag == 0x3b:
            data = data_int(data, "flags_raw", "", "%02x", val[0])
        elif tag == 0x8d:
            data = data_int(data, "report_flags_0", "", "%02x", val[0])
            data = data_int(data, "report_flags_1", "", "%02x", val[1])
            data = data_int(data, "report_flags_2", "", "%02x", val[2])
        elif tag == 0x8a:
            setpoint_raw = (val[0] << 8) | val[1]
            if setpoint_raw != WATTS_VISION_TEMP_UNAVAILABLE:
                data = data_dbl(data, "mode_setpoint_F", "", "%.1f", _tenths(setpoint_raw))
            data = data_str(data, "setpoint_mode", "", None, watts_vision_setpoint_mode_str(val[2]))
        elif tag == 0x4b:
            temperature_raw = (val[0] << 8) | val[1]
            if temperature_raw != WATTS_VISION_TEMP_UNAVAILABLE:
                data = data_dbl(data, "temperature_F", "", "%.1f", _tenths(temperature_raw))
        elif tag == 0x5e:
            temperature_2_raw = (val[0] << 8) | val[1]
            if temperature_2_raw != WATTS_VISION_TEMP_UNAVAILABLE:
                data = data_dbl(data, "temperature_2_F", "", "%.1f", _tenths(temperature_2_raw))
        elif tag == 0xcc:
            floor_limit_1_raw = (val[0] << 8) | val[1]
            floor_limit_2_raw = (val[2] << 8) | val[3]
            if floor_limit_1_raw != 0:
                data = data_dbl(data, "floor_limit_1_F", "", "%.1f", _tenths(floor_limit_1_raw))
            if floor_limit_2_raw != 0:
                data = data_dbl(data, "floor_limit_2_F", "", "%.1f", _tenths(floor_limit_2_raw))
        elif tag == 0x8e:
            data = data_int(data, "setpoint_min_C", "", None, val[0])
            data = data_int(data, "setpoint_max_C", "", None, val[1])
            data = data_str(data, "sensor_mode", "", None, watts_vision_sensor_mode_str(val[2]))
            data = data_int(data, "sensor_flags_raw", "", "%02x", val[2])
        elif tag == 0x4c:
            data = data_int(data, "diagnostic_code", "", "%02x", val[0])
            data = data_int(data, "diagnostic_flags", "", "%02x", val[1])
        else:
            decoder.logf(2, fn, "unknown record tag %02x (%d-byte value)", tag, value_len)

        pos += 1 + value_len

    data = data_str(data, "mic", "", None, "CRC")

    decoder.output_data(data)
    return 1
