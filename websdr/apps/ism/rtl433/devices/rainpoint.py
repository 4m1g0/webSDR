"""Decoder for RainPoint soil temperature and moisture sensor.

Ported from rtl_433 src/devices/rainpoint.c (GPL-2.0-or-later), Copyright (C) 2021 Christian W. Zuckschwerdt
<zany@triq.net>.

Seen on 433.9 MHz. A transmission contains three packets with Manchester coded data.
"""
from ..bit_util import add_nibbles, reflect_bytes, s8
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="rainpoint", name="RainPoint soil temperature and moisture sensor", modulation=OOK_PULSE_PCM,
        short_width=500, long_width=500, reset_limit=1500,
        fields=["model", "id", "channel", "sync", "flags", "status", "temperature_C", "moisture", "mic"])
def rainpoint_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xaa, 0xa9])  # with sync perhaps aaaa 6666 9556

    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[0] < 232 or bitbuffer.bits_per_row[0] > 3000:
        decoder.logf(2, "rainpoint_decode", "bit_per_row %u out of range", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_EARLY  # Unrecognized data

    start_pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)

    if start_pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH
    start_pos += len(preamble_pattern) * 8 - 2  # keep initial data bit

    msg = BitBuffer()
    length = bitbuffer.manchester_decode(0, start_pos, msg, 12 * 8)
    if length - start_pos != 12 * 2 * 8:
        decoder.logf(2, "rainpoint_decode", "Manchester decode failed, got %u bits", length - start_pos)
        return DECODE_ABORT_LENGTH
    msg.invert()

    b = msg.bb[0]
    reflect_bytes(b, 12)
    decoder.log_bitrow(2, "rainpoint_decode", b, 12 * 8, "")

    # Checksum, add nibbles with carry
    sum_ = add_nibbles(b, 10)
    if (sum_ & 0xff) != b[10]:
        decoder.logf(2, "rainpoint_decode", "Checksum failed %04x vs %04x", b[10], sum_)
        return DECODE_FAIL_MIC

    sync = (b[0] << 8) | b[1]  # just a guess
    id_ = (b[2] << 8) | b[3]  # just a guess
    flags = b[4]  # just a guess
    status = (b[5] << 8) | b[6]  # just a guess
    temp_c = float(s8(b[7]))
    moisture = b[8]
    chan = 0  # 9f: CH1, b1: CH2, b7: CH3

    if flags == 0x9f:
        chan = 1
    elif flags == 0xb1:
        chan = 2
    elif flags == 0xb7:
        chan = 3

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "RainPoint-Soil",
        "id", "", DATA_FORMAT, "%04x", DATA_INT, id_,
        "channel", "", DATA_INT, chan,
        "sync", "Sync?", DATA_FORMAT, "%04x", DATA_INT, sync,
        "flags", "Flags?", DATA_FORMAT, "%02x", DATA_INT, flags,
        "status", "Status?", DATA_FORMAT, "%04x", DATA_INT, status,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "moisture", "Moisture", DATA_FORMAT, "%d %%", DATA_INT, moisture,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
