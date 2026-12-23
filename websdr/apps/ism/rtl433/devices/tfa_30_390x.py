"""TFA Dostmann 30.390X T/H sensors series.

Ported from rtl_433 src/devices/tfa_30_390x.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import s16
from ..constants import (DATA_ARRAY, DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_array, data_make
from ..registry import device

TFA_30390X_SYNC_BITLEN = 32
TFA_30390X_MAX_LEN = 36  # ID-A3/A4, the longest frame variant


def tfa_30390x_crc32(msg, num_bytes):
    crc = 0xffffffff
    for n in range(num_bytes):
        crc ^= msg[n]
        for _ in range(8):
            crc = (crc >> 1) ^ 0xedb88320 if (crc & 1) else crc >> 1
    return crc ^ 0xffffffff


def _temp(b, off, shift):
    return (s16((b[off] | (b[off + 1] << 8)) << shift) >> shift) * 0.1


def _u16(b, off):
    return b[off] | (b[off + 1] << 8)


@device(key="tfa_30_390x", name="TFA Dostmann 30.390X T/H sensors series", modulation=FSK_PULSE_PCM,
        short_width=61, long_width=61, tolerance=5, reset_limit=3500,
        fields=["model", "id", "battery_ok", "manual_transmit", "seq_number", "temperature_C", "temperature_C_last",
                "temperature_C_ext", "temperature_C_ext_last", "humidity", "humidity_last", "mic"])
def tfa_30_390x_decode(decoder, bitbuffer):
    sync = bytes([0x4b, 0x2d, 0xd4, 0x2b])

    bitpos = bitbuffer.search(0, 0, sync, TFA_30390X_SYNC_BITLEN)
    if bitpos + TFA_30390X_SYNC_BITLEN + 8 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH  # no sync found, or not even enough bits for the length byte

    lenb = bytearray(1)
    bitbuffer.extract_bytes(0, bitpos + TFA_30390X_SYNC_BITLEN, lenb, 8)
    len_ = lenb[0]
    if len_ != 24 and len_ != 30 and len_ != 36:
        return DECODE_ABORT_LENGTH  # not one of the known frame lengths
    if bitpos + TFA_30390X_SYNC_BITLEN + len_ * 8 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH  # not enough bits left for the full frame

    b = bytearray(TFA_30390X_MAX_LEN + TFA_30390X_SYNC_BITLEN // 8)
    bitbuffer.extract_bytes(0, bitpos, b, TFA_30390X_SYNC_BITLEN + len_ * 8)

    crc_calc = tfa_30390x_crc32(b[4:], len_ - 4)
    crc_frame = (b[len_ + 3] << 24) | (b[len_ + 2] << 16) | (b[len_ + 1] << 8) | b[len_]
    if crc_calc != crc_frame:
        decoder.log(1, "tfa_30_390x_decode", "CRC fail")
        return DECODE_FAIL_MIC

    if not b[5] and not b[6] and not b[7] and not b[8]:
        return DECODE_FAIL_SANITY  # all-zero id

    id_str = "%02X%02X%02X%02X" % (b[5], b[6], b[7], b[8])

    battery_ok = int(not (b[9] & 0x08))
    manual_transmit = (b[9] & 0x02) >> 1
    seq_number = b[10] | (b[11] << 8)

    if b[5] in (0xa0, 0xa6):
        # ID-A0 and ID-A6 share an identical frame layout and only differ in model name.
        if len_ != 30:
            return DECODE_FAIL_SANITY  # length doesn't match this model's frame
        temp_c = [0.0] * 3
        humidity = [0.0] * 3
        for k in range(3):
            temp_c[k] = _temp(b, 12 + k * 6, 5)
            humidity[k] = _u16(b, 14 + k * 6) * 0.1
        data = data_make(
            "model", "", DATA_COND, b[5] == 0xa0, DATA_STRING, "TFA-303908",
            "model", "", DATA_COND, b[5] == 0xa6, DATA_STRING, "TFA-303906",
            "id", "", DATA_STRING, id_str,
            "battery_ok", "Battery OK", DATA_INT, battery_ok,
            "manual_transmit", "Manual Transmit", DATA_INT, manual_transmit,
            "seq_number", "Sequence Number", DATA_INT, seq_number,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c[0],
            "temperature_C_last", "Temp. last", DATA_ARRAY, data_array(DATA_DOUBLE, temp_c),
            "humidity", "Humidity", DATA_FORMAT, "%.1f %%", DATA_DOUBLE, humidity[0],
            "humidity_last", "Humidity last", DATA_ARRAY, data_array(DATA_DOUBLE, humidity),
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1
    if b[5] == 0xa3:
        if len_ != 30:
            return DECODE_FAIL_SANITY
        temp_c = [0.0] * 3
        ext_c = [0.0] * 3
        for k in range(3):
            temp_c[k] = _temp(b, 12 + k * 6, 5)
            ext_c[k] = _temp(b, 14 + k * 6, 5)
        data = data_make(
            "model", "", DATA_STRING, "TFA-303902",
            "id", "", DATA_STRING, id_str,
            "battery_ok", "Battery OK", DATA_INT, battery_ok,
            "manual_transmit", "Manual Transmit", DATA_INT, manual_transmit,
            "seq_number", "Sequence Number", DATA_INT, seq_number,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c[0],
            "temperature_C_last", "Temp. last", DATA_ARRAY, data_array(DATA_DOUBLE, temp_c),
            "temperature_C_ext", "Temperature ext.", DATA_FORMAT, "%.1f C", DATA_DOUBLE, ext_c[0],
            "temperature_C_ext_last", "Temp. ext. last", DATA_ARRAY, data_array(DATA_DOUBLE, ext_c),
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1
    if b[5] == 0xa4:
        if len_ != 36:
            return DECODE_FAIL_SANITY
        temp_c = [0.0] * 3
        humidity = [0.0] * 3
        ext_c = [0.0] * 3
        for k in range(3):
            temp_c[k] = _temp(b, 12 + k * 8, 4)
            humidity[k] = _u16(b, 14 + k * 8) * 0.1
            ext_c[k] = _temp(b, 16 + k * 8, 4)
        data = data_make(
            "model", "", DATA_STRING, "TFA-303905",
            "id", "", DATA_STRING, id_str,
            "battery_ok", "Battery OK", DATA_INT, battery_ok,
            "manual_transmit", "Manual Transmit", DATA_INT, manual_transmit,
            "seq_number", "Sequence Number", DATA_INT, seq_number,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c[0],
            "temperature_C_last", "Temp. last", DATA_ARRAY, data_array(DATA_DOUBLE, temp_c),
            "humidity", "Humidity", DATA_FORMAT, "%.1f %%", DATA_DOUBLE, humidity[0],
            "humidity_last", "Humidity last", DATA_ARRAY, data_array(DATA_DOUBLE, humidity),
            "temperature_C_ext", "Temperature ext.", DATA_FORMAT, "%.1f C", DATA_DOUBLE, ext_c[0],
            "temperature_C_ext_last", "Temp. ext. last", DATA_ARRAY, data_array(DATA_DOUBLE, ext_c),
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1
    if b[5] == 0xa5:
        if len_ != 24:
            return DECODE_FAIL_SANITY
        temp_c = [0.0] * 3
        for k in range(3):
            temp_c[k] = _temp(b, 12 + k * 4, 5)
        data = data_make(
            "model", "", DATA_STRING, "TFA-303901",
            "id", "", DATA_STRING, id_str,
            "battery_ok", "Battery OK", DATA_INT, battery_ok,
            "manual_transmit", "Manual Transmit", DATA_INT, manual_transmit,
            "seq_number", "Sequence Number", DATA_INT, seq_number,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c[0],
            "temperature_C_last", "Temp. last", DATA_ARRAY, data_array(DATA_DOUBLE, temp_c),
            "mic", "Integrity", DATA_STRING, "CRC")
        decoder.output_data(data)
        return 1
    return DECODE_FAIL_SANITY  # unknown model variant byte
