"""ThermoPro TP211B Thermometer (915 MHz FSK).

Ported from rtl_433 src/devices/thermopro_tp211b.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Data layout after the preamble: II II II BT TT aa CC CC (id, battery + 12 bit temperature, fixed 0xaa, checksum).
"""
from ..bit_util import f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

XOR_TABLE = (
    0xC881, 0xC441, 0xC221, 0xC111, 0xC089, 0xC045, 0xC023, 0xC010,
    0xC01F, 0xC00E, 0x6007, 0x9002, 0x4801, 0x8401, 0xE201, 0xD101,
    0xDE01, 0xCF01, 0xC781, 0xC3C1, 0xC1E1, 0xC0F1, 0xC079, 0xC03D,
    0xC029, 0xC015, 0xC00B, 0xC004, 0x6002, 0x3001, 0xB801, 0xFC01,
    0xE801, 0xD401, 0xCA01, 0xC501, 0xC281, 0xC141, 0xC0A1, 0xC051,
    0xC061, 0xC031, 0xC019, 0xC00D, 0xC007, 0xC002, 0x6001, 0x9001,
)


def tp211b_checksum(b):
    checksum = 0x411b  # modified below with final checksum.
    for n in range(6):  # iterate over the bytes in the row.
        for i in range(8):  # iterate over the bits in the byte.
            bit = (b[n] << (i + 1)) & 0x100
            if bit:
                checksum ^= XOR_TABLE[(n * 8) + i]
    return checksum


@device(key="thermopro_tp211b", name="ThermoPro TP211B Thermometer", modulation=FSK_PULSE_PCM, short_width=105,
        long_width=105, reset_limit=1500, fields=["model", "id", "battery_ok", "temperature_C", "mic"])
def thermopro_tp211b_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0x55, 0x2d, 0xd4])
    b = bytearray(8)

    if bitbuffer.num_rows > 1:
        decoder.logf(1, "thermopro_tp211b_decode", "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_FAIL_SANITY
    msg_len = bitbuffer.bits_per_row[0]

    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)

    if offset >= msg_len:
        decoder.log(1, "thermopro_tp211b_decode", "Sync word not found")
        return DECODE_ABORT_EARLY

    if (msg_len - offset) < 64:
        decoder.logf(1, "thermopro_tp211b_decode", "Packet too short: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    offset += len(preamble_pattern) * 8
    bitbuffer.extract_bytes(0, offset, b, 8 * 8)

    # Sanity check: byte 5 should be fixed 0xAA
    if b[5] != 0xaa:
        decoder.log(1, "thermopro_tp211b_decode", "Fixed byte mismatch (expected 0xAA at byte 5)")
        return DECODE_FAIL_SANITY

    if (not b[0] and not b[1] and not b[2] and not b[3] and not b[4]) or \
            (b[0] == 0xff and b[1] == 0xff and b[2] == 0xff and b[3] == 0xff and b[4] == 0xff):
        decoder.log(2, "thermopro_tp211b_decode", "DECODE_FAIL_SANITY data all 0x00 or 0xFF")
        return DECODE_FAIL_SANITY

    checksum_calc = tp211b_checksum(b)
    checksum_from_row = (b[6] << 8) | b[7]
    if checksum_from_row != checksum_calc:
        decoder.logf(2, "thermopro_tp211b_decode", "Checksum error, calculated %04x, expected %04x", checksum_calc,
                     checksum_from_row)
        return DECODE_FAIL_MIC

    decoder.log_bitrow(2, "thermopro_tp211b_decode", b, 64, "MSG")

    id_ = (b[0] << 16) | (b[1] << 8) | b[2]
    temp_raw = ((b[3] & 0x0f) << 8) | b[4]
    temp_c = f32((temp_raw - 500) * f32(0.1))
    low_bat = (b[3] & 0x80) >> 7

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "ThermoPro-TP211B",
        "id", "Id", DATA_FORMAT, "%06x", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not low_bat),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
