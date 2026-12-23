"""AVE TPMS.

Ported from rtl_433 src/devices/tpms_ave.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import crc8, f32
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def tpms_ave_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()

    bitbuffer.differential_manchester_decode(row, bitpos, packet_bits, 160)

    if packet_bits.bits_per_row[row] < 64:
        return DECODE_ABORT_LENGTH  # too short to be a whole packet
    decoder.log_bitbuffer(1, "tpms_ave_decode", packet_bits, "")

    b = packet_bits.bb[row]

    if crc8(b, 8, 0x31, 0xff) != 0:
        return DECODE_FAIL_MIC  # bad checksum

    id_ = (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]
    pressure_raw = b[4]
    temperature = b[5]
    mode = (b[6] >> 6) & 0x3
    battery_raw = (b[6] >> 3) & 0x7
    flags = b[6] & 0x7

    battery_pct = 100  # any other value, i.e. less than 6
    if battery_raw == 6:
        battery_pct = 75  # not full
    elif battery_raw == 7:
        battery_pct = 25  # low

    if mode == 0:
        ratio = f32(2.352)
        offset = f32(47.0)
    elif mode == 2:
        ratio = f32(5.491)
        offset = f32(18.2)
    elif mode == 3:
        ratio = f32(5.491)
        offset = f32(0.0)
    else:  # mode 1 and default
        ratio = f32(2.352)
        offset = f32(0.0)
    pressure = (float(pressure_raw) - offset) * ratio

    id_str = "%08x" % id_

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "AVE",
        "type", "Type", DATA_STRING, "TPMS",
        "id", "Id", DATA_STRING, id_str,
        "mode", "Mode", DATA_FORMAT, "M%d", DATA_INT, mode,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, pressure,
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temperature) - 50.0,
        "battery_ok", "Battery", DATA_INT, int(battery_raw != 7),  # Value 7 means "Low"
        "battery_pct", "Battery level", DATA_INT, battery_pct,
        "flags", "Flags", DATA_FORMAT, "0x%x", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_ave", name="AVE TPMS", modulation=FSK_PULSE_PCM, short_width=100, long_width=100,
        reset_limit=400, tolerance=15,
        fields=["model", "type", "id", "battery_ok", "battery_pct", "mode", "pressure_kPa", "temperature_C", "flags",
                "mic"])
def tpms_ave_callback(decoder, bitbuffer):
    preamble_pattern = bytes([0xcc, 0xcc, 0xcc, 0xcd])  # Raw pattern, before differential Manchester coding

    ret = 0
    events = 0

    for row in range(bitbuffer.num_rows):
        bitpos = 0
        # Find a preamble with enough bits after it that it could be a complete packet
        while True:
            bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 32)
            if bitpos + 132 > bitbuffer.bits_per_row[0]:
                break
            ret = tpms_ave_decode(decoder, bitbuffer, row, bitpos + 32)
            if ret > 0:
                events += ret
                bitpos += 132
            bitpos += 31

    return events if events > 0 else ret
