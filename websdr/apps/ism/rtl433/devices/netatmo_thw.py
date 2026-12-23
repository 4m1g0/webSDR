"""NetAtmo outdoor temp/hum and wind sensors.

Ported from rtl_433 src/devices/netatmo_thw.c (GPL-2.0-or-later), Copyright (C) 2025 Klaus Peter Renner.

FSK PCM, 97.6 kbit/s. Preamble 0xaa.., sync word 0xe712, length byte, data and CRC16 (poly 0x8005, init 0xffff).
Message types: TH status (len 6), TH data (0x19), wind data (0x31), others reported as NetAtmo-THW.
"""
import math

from ..bit_util import crc16, f32, s16, s8
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="netatmo_thw", name="NetAtmo temp/hum and wind sensors", modulation=FSK_PULSE_PCM, short_width=8.5,
        long_width=8.5, reset_limit=800,
        fields=["model", "id", "battery_mV", "signal_dB", "temperature_C", "humidity", "wind_spd_km_h",
                "wind_dir_deg", "raw_a_315", "raw_b_315", "raw_c_045", "raw_d_045", "mic"])
def netatmo_thw_decode(decoder, bitbuffer):
    preamble = bytes([0xaa, 0xaa, 0xe7, 0x12])  # preamble + sync word

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    row = 0
    # Validate message and reject it as fast as possible: check for preamble
    start_pos = bitbuffer.search(row, 0, preamble, len(preamble) * 8)

    if start_pos == bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_EARLY  # no preamble detected

    len_b = bytearray(1)
    bitbuffer.extract_bytes(row, start_pos + len(preamble) * 8, len_b, 8)
    len_ = len_b[0]

    if start_pos + len(preamble) * 8 + (len_ + 2) * 8 > bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_LENGTH  # truncated message

    frame = bytearray(256 + 2 + 1)  # uint8_t max bytes + 2 bytes crc + 1 length byte
    frame[0] = len_

    # Get frame (len don't include the length byte and the crc16 bytes)
    tmp = bytearray(len_ + 3)
    bitbuffer.extract_bytes(row, start_pos + (len(preamble) + 1) * 8, tmp, (len_ + 2) * 8)
    frame[1:1 + len(tmp)] = tmp

    decoder.log_bitrow(2, "netatmo_thw_decode", frame, (len_ + 1) * 8, "frame data")

    crc = crc16(frame, len_ + 1, 0x8005, 0xffff)

    if ((frame[len_ + 1] << 8) | frame[len_ + 2]) != crc:
        decoder.logf(1, "netatmo_thw_decode", "CRC invalid %04x != %04x", (frame[len_ + 1] << 8) | frame[len_ + 2],
                     crc)
        return DECODE_FAIL_MIC
    b = frame

    msg_len = b[0]
    id_ = (b[1] << 24) | (b[2] << 16) | (b[3] << 8) | b[4]
    signal = s8(b[6])

    if msg_len == 6:
        data = data_make(
            "model", "", DATA_STRING, "NetAtmo-TH",
            "id", "ID Code", DATA_FORMAT, "%08x", DATA_INT, id_,
            "signal_dB", "Signal", DATA_FORMAT, "%d dB", DATA_INT, signal,
            "mic", "Integrity", DATA_STRING, "CRC")
    elif msg_len == 0x19:
        battery_mV = (b[8] * 256 + b[7]) * 2
        temp_raw = s16((b[23] << 8) | b[22])  # sign-extend
        temp_c = f32(temp_raw * f32(0.1))
        humidity = b[25]

        data = data_make(
            "model", "", DATA_STRING, "NetAtmo-TH",
            "id", "House Code", DATA_FORMAT, "%08x", DATA_INT, id_,
            "battery_mV", "Battery U", DATA_FORMAT, "%d mV", DATA_INT, battery_mV,
            "signal_dB", "Signal", DATA_FORMAT, "%d dB", DATA_INT, signal,
            "temperature_C", "Temperature", DATA_FORMAT, "%.01f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
            "mic", "Integrity", DATA_STRING, "CRC")
    elif msg_len == 0x31:
        battery_mV = b[8] * 256 + b[7]
        raw_a_315 = s16((b[26] << 8) | b[25])  # sign-extend
        raw_b_315 = s16((b[28] << 8) | b[27])  # sign-extend
        raw_c_045 = s16((b[30] << 8) | b[29])  # sign-extend
        raw_d_045 = s16((b[32] << 8) | b[31])  # sign-extend
        ws315 = raw_a_315 + raw_b_315
        ws45 = raw_c_045 + raw_d_045
        wind_speed = f32(f32(math.sqrt(f32(ws45 * ws45 + ws315 * ws315))) * f32(0.05))
        ang = f32(f32(math.atan2(f32(ws45), f32(ws315))) / f32(math.pi))
        wind_dir = int(f32(f32(ang * 180) + 315)) % 360

        data = data_make(
            "model", "", DATA_STRING, "NetAtmo-Wind",
            "id", "ID Code", DATA_FORMAT, "%08x", DATA_INT, id_,
            "battery_mV", "Battery U", DATA_FORMAT, "%d mV", DATA_INT, battery_mV,
            "signal_dB", "Signal", DATA_FORMAT, "%d dB", DATA_INT, signal,
            "raw_a_315", "raw_a 315°", DATA_FORMAT, "%d", DATA_INT, raw_a_315,
            "raw_b_315", "raw_b 315°", DATA_FORMAT, "%d", DATA_INT, raw_b_315,
            "raw_c_045", "raw_c 045°", DATA_FORMAT, "%d", DATA_INT, raw_c_045,
            "raw_d_045", "raw_d 045°", DATA_FORMAT, "%d", DATA_INT, raw_d_045,
            "wind_spd_km_h", "Wind Speed", DATA_FORMAT, "%.01f km/h", DATA_DOUBLE, wind_speed,
            "wind_dir_deg", "Wind Dir", DATA_FORMAT, "%u °", DATA_INT, wind_dir,
            "mic", "Integrity", DATA_STRING, "CRC")
    else:
        data = data_make(
            "model", "", DATA_STRING, "NetAtmo-THW",
            "id", "ID Code", DATA_FORMAT, "%08x", DATA_INT, id_,
            "signal_dB", "Signal", DATA_FORMAT, "%d dB", DATA_INT, signal,
            "mic", "Integrity", DATA_STRING, "CRC")

    decoder.output_data(data)
    return 1
