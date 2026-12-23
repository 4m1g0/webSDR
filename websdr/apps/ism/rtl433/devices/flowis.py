"""Flowis water meter.

Ported from rtl_433 src/devices/flowis.c (GPL-2.0-or-later), Copyright (C) 2023 Benjamin Larsson, heavily based on
marlec_solar.c Copyright (C) 2021 Christian W. Zuckschwerdt <zany@triq.net>.

Preamble (0xA or 0x5) then the CC110x sync word d391 d391. Message type 1 (0x15 bytes): meter id, bit-packed timestamp,
volume, alarm, backflow; type 2: seven monthly consumption values. CRC-16 poly 0x8005 init 0xFFFF over the data after sync.
"""
from ..bit_util import crc16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="flowis", name="Flowis flow meters", modulation=FSK_PULSE_PCM, short_width=10, long_width=10,
        reset_limit=5000,
        fields=["model", "id", "msg_type", "volume_m3", "device_time", "alarm", "backflow", "consumption_month_0_m3",
                "consumption_month_1_m3", "consumption_month_2_m3", "consumption_month_3_m3",
                "consumption_month_4_m3", "consumption_month_5_m3", "consumption_month_6_m3", "mic"])
def flowis_decode(decoder, bitbuffer):
    fn = "flowis_decode"
    preamble = bytes([0xaa, 0xaa,  # preamble
                      0xd3, 0x91, 0xd3, 0x91])  # sync word

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    row = 0
    # Validate message and reject it as fast as possible : check for preamble
    start_pos = bitbuffer.search(row, 0, preamble, len(preamble) * 8)

    if start_pos == bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_EARLY  # no preamble detected

    if start_pos + (len(preamble) + 1) * 8 > bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_LENGTH  # missing length byte

    len_buf = bytearray(1)
    bitbuffer.extract_bytes(row, start_pos + len(preamble) * 8, len_buf, 8)
    length = len_buf[0]

    if start_pos + len(preamble) * 8 + (length + 3) * 8 > bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_LENGTH  # truncated message

    frame = bytearray(256 + 2 + 1)  # uint8_t max bytes + 2 bytes crc + 1 length byte
    frame[0] = length
    # Get frame (len don't include the length byte and the crc16 bytes)
    bitbuffer.extract_bytes(row, start_pos + (len(preamble) + 1) * 8, memoryview(frame)[1:], (length + 2) * 8)

    decoder.log_bitrow(2, fn, frame, (length + 1) * 8, "frame data")

    crc = crc16(frame, length + 1, 0x8005, 0xffff)

    if ((frame[length + 1] << 8) | frame[length + 2]) != crc:
        decoder.logf(1, fn, "CRC invalid %04x != %04x", (frame[length + 1] << 8) | frame[length + 2], crc)
        return DECODE_FAIL_MIC
    b = frame
    type_ = b[1]

    if type_ != 1 and type_ != 2:
        return DECODE_ABORT_EARLY
    if (type_ == 1 and length < 15) or (type_ == 2 and length < 19):
        return DECODE_ABORT_LENGTH

    id_ = b[5] << 24 | b[4] << 16 | b[3] << 8 | b[2]
    if type_ == 2:
        consumption = []
        for month in range(7):
            offset = 6 + month * 2
            consumption.append((b[offset] | b[offset + 1] << 8) / 1000.0)

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Flowis",
            "id", "Meter id", DATA_INT, id_,
            "msg_type", "Message Type", DATA_INT, type_,
            "consumption_month_0_m3", "Current month", DATA_FORMAT, "%.3f m3", DATA_DOUBLE, consumption[0],
            "consumption_month_1_m3", "1 month ago", DATA_FORMAT, "%.3f m3", DATA_DOUBLE, consumption[1],
            "consumption_month_2_m3", "2 months ago", DATA_FORMAT, "%.3f m3", DATA_DOUBLE, consumption[2],
            "consumption_month_3_m3", "3 months ago", DATA_FORMAT, "%.3f m3", DATA_DOUBLE, consumption[3],
            "consumption_month_4_m3", "4 months ago", DATA_FORMAT, "%.3f m3", DATA_DOUBLE, consumption[4],
            "consumption_month_5_m3", "5 months ago", DATA_FORMAT, "%.3f m3", DATA_DOUBLE, consumption[5],
            "consumption_month_6_m3", "6 months ago", DATA_FORMAT, "%.3f m3", DATA_DOUBLE, consumption[6],
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1
    volume = b[13] << 16 | b[12] << 8 | b[11]

    fts_year = b[10] >> 2
    fts_mth = (b[9] >> 6) | (b[10] & 3) << 2
    fts_day = (b[9] & 0x3E) >> 1
    fts_hour = (b[8] >> 4) | ((b[9] & 1) << 4)
    fts_min = ((b[8] & 0xF) << 2) | ((b[7] & 0xC0) >> 6)
    fts_sec = b[7] & 0x3F
    fts_str = "%4d-%02d-%02dT%02d:%02d:%02d" % (fts_year + 2000, fts_mth, fts_day, fts_hour, fts_min, fts_sec)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Flowis",
        "id", "Meter id", DATA_INT, id_,
        "msg_type", "Message Type", DATA_INT, type_,
        "volume_m3", "Volume", DATA_FORMAT, "%.3f m3", DATA_DOUBLE, volume / 1000.0,
        "device_time", "Device time", DATA_STRING, fts_str,
        "alarm", "Alarm", DATA_INT, b[15],
        "backflow", "Backflow", DATA_INT, b[14],
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
