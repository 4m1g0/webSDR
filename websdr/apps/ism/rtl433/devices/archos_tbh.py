"""Decoder for TBH Archos devices (https://www.projet-tbh.fr).

Ported from rtl_433 src/devices/archos_tbh.c (GPL-2.0-or-later), Copyright (C) 2019 duc996.

FSK PCM, 433.93 MHz, 212 us symbol time. Frame: preamble ``0xaaaa``, sync word ``0xd391d391``, length, payload,
CRC16 (poly 0x8005, init 0xffff). The application data is obfuscated by ``data[n] ^ data[n-1] ^ info[n % 16]``.
Frame types: 1 raw data (power index), 2 weather, 3 battery level, 4 battery low.
"""
from ..bit_util import crc16, crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

_INFO = bytes([0x19, 0xF8, 0x28, 0x30, 0x6d, 0x0c, 0x94, 0x54, 0x22, 0xf2, 0x37, 0xc9, 0x66, 0xa3, 0x97, 0x57])


@device(key="archos_tbh", name="TBH weather sensor", modulation=FSK_PULSE_PCM, short_width=212, long_width=212,
        reset_limit=3000,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "power_idx", "power_max", "timestamp",
                "mic"])
def archos_tbh_decode(decoder, bitbuffer):
    fn = "archos_tbh_decode"
    preamble = bytes([0xaa, 0xaa, 0xd3, 0x91, 0xd3, 0x91])  # preamble + sync word

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    row = 0

    # Validate message and reject it as fast as possible : check for preamble
    start_pos = bitbuffer.search(row, 0, preamble, len(preamble) * 8)
    if start_pos == bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_EARLY  # no preamble detected

    # check min length
    if bitbuffer.bits_per_row[row] < 12 * 8:  # sync(4) + preamble(4) + len(1) + data(1) + crc(2)
        return DECODE_ABORT_LENGTH

    lenb = bytearray(1)
    bitbuffer.extract_bytes(row, start_pos + len(preamble) * 8, lenb, 8)
    length = lenb[0]
    if length > 60:
        decoder.logf(1, fn, "packet to large (%d bytes), drop it", length)
        return DECODE_ABORT_LENGTH

    frame = bytearray(63)  # arbitrary limit of 60 bytes + 2 bytes crc
    frame[0] = length
    # Get frame (len don't include the length byte and the crc16 bytes)
    tmp = bytearray(length + 3)
    bitbuffer.extract_bytes(row, start_pos + (len(preamble) + 1) * 8, tmp, (length + 2) * 8)
    frame[1:1 + length + 2] = tmp[:length + 2]
    decoder.log_bitrow(2, fn, frame, (length + 1) * 8, "frame data")

    crc = crc16(frame, length + 1, 0x8005, 0xffff)
    if (frame[length + 1] << 8 | frame[length + 2]) != crc:
        decoder.logf(1, fn, "CRC invalid %04x != %04x", frame[length + 1] << 8 | frame[length + 2], crc)
        return DECODE_FAIL_MIC

    payload = bytearray(62)
    payload[0] = frame[1] ^ _INFO[0]
    for i in range(1, length):
        payload[i] = frame[i] ^ frame[i + 1] ^ _INFO[i % len(_INFO)]
    decoder.log_bitrow(2, fn, payload, length * 8, "frame data")

    type_ = payload[4]
    id_ = payload[0] | payload[1] << 8 | payload[2] << 16 | payload[3] << 24

    if type_ == 1:
        # raw data
        decoder.logf(1, fn, "raw data from ID: %08x", id_)
        if length < 6:  # (C reads out of bounds here)
            return DECODE_FAIL_SANITY
        payload[4] = length - 4  # write len for crc (len - 4b ID)
        decoder.log_bitrow(2, fn, payload[4:], (length - 4) * 8, "data")
        c = crc8(payload[4:], length - 5, 0x07, 0x00)
        if c != payload[length - 1]:
            decoder.log(1, fn, "crc error")
            return DECODE_FAIL_MIC
        idx = payload[6] << 16 | payload[7] << 8 | payload[8]
        ts = payload[9] << 16 | payload[10] << 8 | payload[11]
        max_power = payload[12] << 8 | payload[13]
        decoder.logf(2, fn, "index: %d, timestamp: %d, maxPower: %d", idx, ts, max_power)
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Archos-TBH",
            "id", "Station ID", DATA_FORMAT, "%08X", DATA_INT, id_,
            "power_idx", "Power index", DATA_FORMAT, "%d", DATA_INT, idx,
            "power_max", "Power max", DATA_FORMAT, "%d", DATA_INT, max_power,
            "timestamp", "Timestamp", DATA_FORMAT, "%d s", DATA_INT, ts // 8,
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1
    elif type_ == 2:
        # temp and humidity
        temp_raw = (payload[6] << 8 | payload[5]) - 2732
        temp_c = f32(temp_raw * f32(0.1))
        humidity = payload[7]
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Archos-TBH",
            "id", "Station ID", DATA_FORMAT, "%08X", DATA_INT, id_,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
            "humidity", "Humidity", DATA_FORMAT, "%d %%", DATA_INT, humidity,
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1
    elif type_ == 3:
        # bat level, 0-100%
        batt_level = payload[5]
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Archos-TBH",
            "id", "Station ID", DATA_FORMAT, "%08X", DATA_INT, id_,
            "battery_ok", "Battery level", DATA_FORMAT, "%0.2f", DATA_DOUBLE, batt_level * 0.01,
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1
    elif type_ == 4:
        # battery low
        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Archos-TBH",
            "id", "Station ID", DATA_FORMAT, "%08X", DATA_INT, id_,
            "battery_ok", "Battery level", DATA_INT, 0,  # fixed
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1
    decoder.log(1, fn, "unknown frame received")
    return DECODE_FAIL_SANITY
