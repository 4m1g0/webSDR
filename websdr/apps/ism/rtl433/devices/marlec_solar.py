"""Decoder for Marlec Solar iBoost+ devices.

Ported from rtl_433 src/devices/marlec_solar.c (GPL-2.0-or-later), Copyright (C) 2021 Christian W. Zuckschwerdt
<zany@triq.net>.

FSK PCM, 868.3 MHz, 20 us bit time. Preamble {32} 0xaaaaaaaa, sync {32} 0xd391d391, length {8}, payload, CRC16
poly 0x8005 init 0xffff.
"""
from ..bit_util import crc16, s16
from ..constants import (DATA_COND, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

SAVED_TODAY = 0xCA
SAVED_YESTERDAY = 0xCB
SAVED_LAST_7 = 0xCC
SAVED_LAST_28 = 0xCD
SAVED_TOTAL = 0xCE


@device(key="marlec_solar", name="Marlec Solar iBoost+ sensors", modulation=FSK_PULSE_PCM, short_width=20,
        long_width=20, reset_limit=300, priority=10,
        fields=["model", "boost_time", "solar_off", "tank_hot", "battery_low", "heating", "import_val", "saved_today",
                "saved_yesterday", "saved_last_7", "saved_last_28", "saved_total", "raw", "mic"])
def marlec_solar_decode(decoder, bitbuffer):
    preamble = bytes([0xaa, 0xaa, 0xd3, 0x91, 0xd3, 0x91])  # preamble + sync word

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    row = 0
    # Validate message and reject it as fast as possible: check for preamble
    start_pos = bitbuffer.search(row, 0, preamble, len(preamble) * 8)

    if start_pos == bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_EARLY  # no preamble detected

    # check min length
    if bitbuffer.bits_per_row[row] < 12 * 8:  # sync(4) + preamble(4) + len(1) + data(1) + crc(2)
        return DECODE_ABORT_LENGTH

    len_b = bytearray(1)
    bitbuffer.extract_bytes(row, start_pos + len(preamble) * 8, len_b, 8)
    len_ = len_b[0]

    # usual lengths seem to be 37 (0x25), 105 (0x69), 66 (0x42)
    if len_ > 105:
        decoder.logf(1, "marlec_solar_decode", "packet to large (%d bytes), drop it", len_)
        return DECODE_ABORT_LENGTH

    frame = bytearray(108)  # arbitrary limit of 1 len byte + 105 data bytes + 2 bytes crc
    frame[0] = len_
    # Get frame (len doesn't include the length byte or the crc16 bytes)
    tmp = bytearray(len_ + 3)
    bitbuffer.extract_bytes(row, start_pos + (len(preamble) + 1) * 8, tmp, (len_ + 2) * 8)
    frame[1:1 + len(tmp)] = tmp

    decoder.log_bitrow(2, "marlec_solar_decode", frame, (len_ + 1) * 8, "frame data")

    crc = crc16(frame, len_ + 1, 0x8005, 0xffff)

    if ((frame[len_ + 1] << 8) | frame[len_ + 2]) != crc:
        decoder.logf(1, "marlec_solar_decode", "CRC invalid %04x != %04x",
                     (frame[len_ + 1] << 8) | frame[len_ + 2], crc)
        return DECODE_FAIL_MIC

    frame_type = frame[3]
    boost_time = frame[6]  # boost time remaining (minutes)
    solar_off = frame[7]
    tank_hot = frame[8]
    battery_low = frame[13]
    heating = s16(frame[17] | (frame[18] << 8))
    import_val = frame[19] | (frame[20] << 8) | (frame[21] << 16) | (frame[22] << 24)
    saved_type = frame[25]
    saved_val = frame[26] | (frame[27] << 8) | (frame[28] << 16) | (frame[29] << 24)

    frame_str = "".join("%02x" % frame[i + 1] for i in range(len_))

    is_data = frame_type == 0x22
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Marlec-Solar",
        "boost_time", "", DATA_COND, is_data, DATA_INT, boost_time,
        "solar_off", "", DATA_COND, is_data, DATA_INT, solar_off,
        "tank_hot", "", DATA_COND, is_data, DATA_INT, tank_hot,
        "battery_low", "", DATA_COND, is_data, DATA_INT, battery_low,
        "heating", "", DATA_COND, is_data, DATA_INT, heating,
        "import_val", "", DATA_COND, is_data, DATA_INT, import_val,
        "saved_today", "", DATA_COND, is_data and saved_type == SAVED_TODAY, DATA_INT, saved_val,
        "saved_yesterday", "", DATA_COND, is_data and saved_type == SAVED_YESTERDAY, DATA_INT, saved_val,
        "saved_last_7", "", DATA_COND, is_data and saved_type == SAVED_LAST_7, DATA_INT, saved_val,
        "saved_last_28", "", DATA_COND, is_data and saved_type == SAVED_LAST_28, DATA_INT, saved_val,
        "saved_total", "", DATA_COND, is_data and saved_type == SAVED_TOTAL, DATA_INT, saved_val,
        "raw", "Raw data", DATA_STRING, frame_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
