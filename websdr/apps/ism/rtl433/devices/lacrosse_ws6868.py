"""LaCrosse WS6868 weather station sensors (TX231RW wind/rain, TX232TH-LCD temperature/humidity).

Ported from rtl_433 src/devices/lacrosse_ws6868.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

FSK_PCM at 58 us/bit with a fixed 32 bit preamble/sync 0xd2aa2dd4. Common header after the preamble:
    ID:24h BAT:1b TEST:1b CHANNEL:2b COUNTER:3b ?:1b
TX232TH-LCD: TEMP:12d HUM:12d CRC:8h (CRC-8 poly 0x31 init 0x00 over 7 bytes).
TX231RW: 6 unknown bytes, CRC:8h (over 10 bytes), CHECKSUM:8h (sum of the preceding 11 bytes).
"""
from ..bit_util import add_bytes, crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

WS6868_PREAMBLE_BITLEN = 32
ws6868_preamble = bytes([0xd2, 0xaa, 0x2d, 0xd4])


def ws6868_parse_header(b):
    """Common header fields, same layout for both sensors: (id, battery_low, test, channel, counter)."""
    id_ = (b[0] << 16) | (b[1] << 8) | b[2]
    battery_low = (b[3] >> 7) & 1
    test = (b[3] >> 6) & 1
    channel = (b[3] >> 4) & 3
    counter = (b[3] >> 1) & 7
    return id_, battery_low, test, channel, counter


@device(key="lacrosse_ws6868_tx232th", name="LaCrosse WS6868 TX232TH-LCD temperature/humidity sensor",
        modulation=FSK_PULSE_PCM, short_width=58, long_width=58, reset_limit=2000,
        fields=["model", "id", "channel", "battery_ok", "test", "counter", "temperature_C", "humidity", "mic"])
def lacrosse_ws6868_tx232th_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    pos = bitbuffer.search(0, 0, ws6868_preamble, WS6868_PREAMBLE_BITLEN)
    if pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY
    pos += WS6868_PREAMBLE_BITLEN
    if bitbuffer.bits_per_row[0] - pos < 64:
        return DECODE_ABORT_LENGTH
    b = bytearray(9)
    bitbuffer.extract_bytes(0, pos, b, 64)
    crc = crc8(b, 7, 0x31, 0x00)
    if crc != b[7]:
        decoder.logf(1, "lacrosse_ws6868_tx232th_decode", "CRC invalid %02x != %02x", crc, b[7])
        return DECODE_FAIL_MIC
    id_, battery_low, test, channel, counter = ws6868_parse_header(b)
    temp_raw = (b[4] << 4) | (b[5] >> 4)
    humidity = ((b[5] & 0x0f) << 8) | b[6]
    temp_c = f32((temp_raw - 500) * f32(0.1))
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "LaCrosse-TX232TH",
        "id", "", DATA_FORMAT, "%06x", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel + 1,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "test", "Test", DATA_INT, test,
        "counter", "Counter", DATA_INT, counter,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="lacrosse_ws6868_tx231rw", name="LaCrosse WS6868 TX231RW wind/rain sensor", modulation=FSK_PULSE_PCM,
        short_width=58, long_width=58, reset_limit=2000,
        fields=["model", "id", "channel", "battery_ok", "test", "counter", "data_raw", "mic"])
def lacrosse_ws6868_tx231rw_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    pos = bitbuffer.search(0, 0, ws6868_preamble, WS6868_PREAMBLE_BITLEN)
    if pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY
    pos += WS6868_PREAMBLE_BITLEN
    if bitbuffer.bits_per_row[0] - pos < 96:
        return DECODE_ABORT_LENGTH
    b = bytearray(13)
    bitbuffer.extract_bytes(0, pos, b, 96)
    crc = crc8(b, 10, 0x31, 0x00)
    checksum = add_bytes(b, 11) & 0xff
    if crc != b[10] or checksum != b[11]:
        decoder.logf(1, "lacrosse_ws6868_tx231rw_decode", "CRC/checksum invalid %02x/%02x != %02x/%02x",
                     crc, checksum, b[10], b[11])
        return DECODE_FAIL_MIC
    id_, battery_low, test, channel, counter = ws6868_parse_header(b)
    data_raw = "".join("%02x" % b[4 + i] for i in range(6))
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "LaCrosse-TX231RW",
        "id", "", DATA_FORMAT, "%06x", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel + 1,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "test", "Test", DATA_INT, test,
        "counter", "Counter", DATA_INT, counter,
        "data_raw", "Undecoded data", DATA_STRING, data_raw,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
