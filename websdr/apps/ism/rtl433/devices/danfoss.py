"""Danfoss CFR Thermostat sensor protocol.

Ported from rtl_433 src/devices/danfoss.c (GPL-2.0-or-later), Copyright (C) 2016 Tommy Vestermark.

FSK PCM, 4b/6b encoded nibbles, CRC16 poly 0x1021. Example (255 bits):
2a aa aa ... aa 36 5c a9 a6 93 6c 4d a6 a9 6a 6b 29 4f 19 72 b2 (decoded nibbles E02 111E C4 6616 7C14 B02C).
"""
from ..bit_util import crc16, f32
from ..bitbuffer import bitrow_get_byte
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

NUM_BYTES = 10  # Output contains 21 nibbles, but skip first nibble 0xE, as it is not part of CRC
HEADER = bytes([0x36, 0x5c])  # Encoded prefix. Full prefix is 3 nibbles => 18 bits (but checking 16 is ok)

# Mapping from 6 bits to 4 bits
_NIBBLE_MAP = {0x0B: 0xD, 0x0D: 0xE, 0x0E: 0x3, 0x13: 0x4, 0x15: 0xA, 0x16: 0xF, 0x19: 0x9, 0x1A: 0x6,
               0x25: 0x0, 0x26: 0x7, 0x29: 0x1, 0x2A: 0x5, 0x2C: 0xC, 0x31: 0xB, 0x32: 0x2, 0x34: 0x8}


def danfoss_decode_nibble(byte):
    return _NIBBLE_MAP.get(byte, 0xFF)  # 0xFF = error


@device(key="danfoss_CFR", name="Danfoss CFR Thermostat", modulation=FSK_PULSE_PCM, short_width=100,
        long_width=100, reset_limit=500,
        fields=["model", "id", "temperature_C", "setpoint_C", "switch", "mic"])
def danfoss_cfr_callback(decoder, bitbuffer):
    bytes_ = bytearray(NUM_BYTES)

    # Validate package
    bits = bitbuffer.bits_per_row[0]
    if 246 <= bits <= 260:  # Normal size is 255, but allow for some noise in preamble
        # Find a package
        bit_offset = bitbuffer.search(0, 112, HEADER, len(HEADER) * 8)
        if bits - bit_offset < 126:  # Package should be at least 126 bits
            decoder.log_bitbuffer(1, "danfoss_cfr_callback", bitbuffer,
                                  "Danfoss: short package. Header index: %u" % bit_offset)
            return DECODE_ABORT_LENGTH
        bit_offset += 6  # Skip first nibble 0xE to get byte alignment and remove from CRC calculation

        # Decode input 6 bit nibbles to output 4 bit nibbles (packed in bytes)
        for n in range(NUM_BYTES):
            nibble_h = danfoss_decode_nibble(bitrow_get_byte(bitbuffer.bb[0], n * 12 + bit_offset) >> 2)
            nibble_l = danfoss_decode_nibble(bitrow_get_byte(bitbuffer.bb[0], n * 12 + bit_offset + 6) >> 2)
            if nibble_h > 0xF or nibble_l > 0xF:
                decoder.log_bitbuffer(1, "danfoss_cfr_callback", bitbuffer, "Danfoss: 6b/4b decoding error")
                return DECODE_FAIL_SANITY
            bytes_[n] = (nibble_h << 4) | nibble_l

        decoder.log_bitrow(1, "danfoss_cfr_callback", bytes_, NUM_BYTES * 8, "Danfoss: Raw 6b/4b decoded")

        # Validate Prefix and CRC
        crc_calc = crc16(bytes_, NUM_BYTES - 2, 0x1021, 0x0000)
        if bytes_[0] != 0x02 or crc_calc != ((bytes_[8] << 8) | bytes_[9]):
            decoder.log(1, "danfoss_cfr_callback", "Danfoss: Prefix or CRC error.")
            return DECODE_FAIL_MIC

        # Decode data
        id_ = (bytes_[1] << 8) | bytes_[2]
        sw = bytes_[3] & 0x0F
        if sw == 2:
            str_sw = "DAY"
        elif sw == 4:
            str_sw = "TIMER"
        elif sw == 8:
            str_sw = "NIGHT"
        else:
            str_sw = "ERROR"
        temp_meas = f32(bytes_[5] + f32(bytes_[4] / f32(256.0)))
        temp_setp = f32(bytes_[7] + f32(bytes_[6] / f32(256.0)))

        data = data_make(
            "model", "", DATA_STRING, "Danfoss-CFR",
            "id", "ID", DATA_INT, id_,
            "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_meas,
            "setpoint_C", "Setpoint", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_setp,
            "switch", "Switch", DATA_STRING, str_sw,
            "mic", "Integrity", DATA_STRING, "CRC",
            None)
        decoder.output_data(data)
        return 1

    return DECODE_ABORT_LENGTH
