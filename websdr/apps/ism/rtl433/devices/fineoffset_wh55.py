"""Fine Offset / Ecowitt WH55 water leak sensor.

Ported from rtl_433 src/devices/fineoffset_wh55.c (GPL-2.0-or-later), Copyright (C) 2023 Christian W. Zuckschwerdt
<zany@triq.net>, protocol analysis by @cdavis289, test data by @AhrBee.

Data format (after aa aa aa 2d d4): ``MM FI II II BB VV VV AD XX ?? ?? ??``. Collides with Fine Offset WH1050 /
TFA 30.3151 which starts with ``aa aa aa 2d d4 5``.
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="fineoffset_wh55", name="Fine Offset / Ecowitt WH55 water leak sensor", modulation=FSK_PULSE_PCM,
        short_width=60, long_width=60, reset_limit=2500,
        fields=["model", "id", "channel", "battery_ok", "raw_value", "sensitivity", "alarm", "mic"])
def fineoffset_wh55_decode(decoder, bitbuffer):
    preamble = bytes([0xAA, 0x2D, 0xD4, 0x55])  # part of preamble, sync word, and message type

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY  # We expect a single row

    bitpos = bitbuffer.search(0, 0, preamble, 32)
    bitpos += 24  # Start at message type
    if bitpos + 9 * 8 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY  # No full message found

    b = bytearray(12)
    bitbuffer.extract_bytes(0, bitpos, b, 12 * 8)

    if crc8(b, 9, 0x31, 0x00):
        return 0  # DECODE_FAIL_MIC

    decoder.log_bitrow(1, "fineoffset_wh55_decode", b, 12 * 8, "Message data")

    channel = (b[1] >> 4) + 1
    device_id = (b[2] << 8) | b[3]
    battery = f32(b[4] * f32(0.2))  # 0x01 = 20%, 0x02 = 40%, 0x03 = 60%, 0x04 = 80%, 0x05 = 100%
    raw_value = (b[5] << 8) | b[6]

    # Left bit, 1 = High Sensitivity, 0 = Low Sensitivity, Right Bit: 1 = Alarm On, 0 = Alarm Off
    sensitivity = (b[7] >> 7) & 1
    alarm = (b[7] >> 6) & 1

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Fineoffset-WH55",
        "id", "ID", DATA_FORMAT, "%05X", DATA_INT, device_id,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery level", DATA_DOUBLE, battery,
        "raw_value", "Raw Value", DATA_INT, raw_value,
        "sensitivity", "Sensitivity", DATA_INT, sensitivity,
        "alarm", "Alarm", DATA_INT, alarm,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
