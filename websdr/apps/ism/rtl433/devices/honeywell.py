"""Honeywell (Ademco) Door/Window Sensors (345 MHz): 5811, 2Gig DW10/DW11, RE208 repeater, 2GIG-GB1-345.

Ported from rtl_433 src/devices/honeywell.c (GPL-2.0-or-later), Copyright (C) 2016 adam1010, (C) 2019 Christian W.
Zuckschwerdt <zany@triq.net>.

64 bit packets ``PP PP C IIIII EE SS SS`` (16 bit preamble/sync ff fe, 4 bit channel, 20 bit serial, 8 bit event, 16 bit
CRC). Demodulated as raw PCM (half-bit width ~136 us); the preamble search and the Manchester decoding are done
explicitly here.
"""
from ..bit_util import crc16
from ..bitbuffer import BitBuffer
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device

# full preamble is 0xFFFE decoded, i.e. 0x555556 (24 bits) raw Manchester before decoding
_PREAMBLE_PATTERN = bytes([0x55, 0x55, 0x56])


@device(key="honeywell", name="Honeywell Door/Window Sensor, 2Gig DW10/DW11, RE208 repeater",
        modulation=OOK_PULSE_PCM, short_width=136, long_width=136, reset_limit=408,
        fields=["model", "id", "channel", "event", "state", "contact_open", "reed_open", "alarm", "tamper",
                "battery_ok", "heartbeat", "mic"])
def honeywell_decode(decoder, bitbuffer):
    row = 0  # we expect a single row only. reduce collisions
    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[row] < 120:
        return DECODE_ABORT_LENGTH

    raw_len = bitbuffer.bits_per_row[row]
    b = bytearray(10)
    channel = 0
    device_id = 0
    crc = 0
    len_ = 0
    raw_pos = 0
    found = 0

    while True:
        raw_pos = bitbuffer.search(row, raw_pos, _PREAMBLE_PATTERN, 24)
        if not (raw_pos + 24 < raw_len):
            break
        decoded = BitBuffer()
        bitbuffer.manchester_decode(row, raw_pos + 24, decoded, 96)
        raw_pos += 1  # try the next possible (possibly off-by-one) match too

        len_ = decoded.bits_per_row[0]
        if len_ < 48:
            continue
        for i in range(10):
            b[i] = decoded.bb[0][i]

        channel = b[0] >> 4
        device_id = ((b[0] & 0xf) << 16) | (b[1] << 8) | b[2]
        crc = (b[4] << 8) | b[5]

        if device_id == 0 and crc == 0:
            continue  # Reduce collisions

        if channel in (0x2, 0x4, 0x9, 0xA, 0xC):
            # 2GIG brand, also Type 0xC for Tilt Sensor
            crc_calculated = crc16(b, 4, 0x8050, 0)
        else:  # channel == 0x8
            crc_calculated = crc16(b, 4, 0x8005, 0)
        if crc == crc_calculated:
            found = 1
            break
    if not found:
        return DECODE_FAIL_MIC  # Not a valid packet

    if len_ > 50:  # DW11
        decoder.log_bitrow(1, "honeywell_decode", b, (80 if len_ > 80 else len_), "")

    event = b[3]
    # decoded event bits: CTRABHUU
    contact = (event & 0x80) >> 7
    tamper = (event & 0x40) >> 6
    reed = (event & 0x20) >> 5
    alarm = (event & 0x10) >> 4
    battery_low = (event & 0x08) >> 3
    heartbeat = (event & 0x04) >> 2

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Honeywell-Security",
        "id", "", DATA_FORMAT, "%05x", DATA_INT, device_id,
        "channel", "", DATA_INT, channel,
        "event", "", DATA_FORMAT, "%02x", DATA_INT, event,
        "state", "", DATA_STRING, "open" if contact else "closed",  # Ignore the reed switch legacy.
        "contact_open", "", DATA_INT, contact,
        "reed_open", "", DATA_INT, reed,
        "alarm", "", DATA_INT, alarm,
        "tamper", "", DATA_INT, tamper,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "heartbeat", "", DATA_INT, heartbeat,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
