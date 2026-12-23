"""Ecowitt Wireless Outdoor Thermometer WH53/WH0280/WH0281A.

Ported from rtl_433 src/devices/ecowitt.c (GPL-2.0-or-later), Copyright 2019 Google LLC.

55-bit one-row data packet: 7-bit header (1111111), model code 0x53, sensor id, 2-bit channel, 10-bit temperature
in tenths of degrees C starting from -40C, trailer 0xff, CRC-8 (poly 0x31, init 0) skipping the first 7 bits.
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="ecowitt", name="Ecowitt Wireless Outdoor Thermometer WH53/WH0280/WH0281A", modulation=OOK_PULSE_PWM,
        short_width=500, long_width=1480, gap_limit=1500, reset_limit=2000, sync_width=0,
        fields=["model", "id", "channel", "temperature_C", "mic"])
def ecowitt_decode(decoder, bitbuffer):
    # preamble and model code nominally 7+8 bit, look for 12 bit only #2933
    preamble_pattern = bytes([0xf5, 0x30])

    # All Ecowitt packets have one row.
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_LENGTH

    pos = bitbuffer.search(0, 0, preamble_pattern, 12)

    # Preamble found ?
    if pos >= bitbuffer.bits_per_row[0]:
        decoder.logf(2, "ecowitt_decode", "Preamble not found")
        return DECODE_ABORT_EARLY

    # 4 + 6*8 bit required
    if (bitbuffer.bits_per_row[0] - pos) < 52:
        decoder.logf(2, "ecowitt_decode", "Too short")
        return DECODE_ABORT_EARLY

    # Byte-align the rest of the message by skipping the first 4 bit.
    b = bytearray(6)
    bitbuffer.extract_bytes(0, pos + 4, b, len(b) * 8)  # Skip first 4 bit but keep model 0x53 needed for crc
    decoder.log_bitrow(2, "ecowitt_decode", b, len(b) * 8, "MSG")

    # check crc, poly 0x31, init 0x00
    if crc8(b, 6, 0x31, 0):
        return DECODE_FAIL_MIC

    # Randomly generated at boot time sensor ID.
    sensor_id = b[1]
    channel = b[2] >> 4  # First nybble.
    channel += 1  # Convert 0-indexed wire protocol to 1-indexed channels on the device UI
    if channel > 3:
        return DECODE_FAIL_SANITY  # The switch only has 1-3.

    # All Ecowitt packets have bits 27 and 28 set to 0
    if (b[2] & (4 | 8)) != 0:
        return DECODE_ABORT_EARLY

    # Temperature is next 10 bits
    temp_raw = ((b[2] & 0x3) << 8) | b[3]
    temp_c = f32((temp_raw - 400) * f32(0.1))

    # All Ecowitt observed packets have bits 39-48 set.
    if b[4] != 0xFF:
        return DECODE_ABORT_EARLY

    data = data_make(
        "model", "", DATA_STRING, "Ecowitt-WH53",
        "id", "Id", DATA_INT, sensor_id,
        "channel", "Channel", DATA_INT, channel,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CRC",
        None)
    decoder.output_data(data)
    return 1
