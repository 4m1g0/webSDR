"""Decoder for Atech-WS308 temperature sensor ("433 tech remote sensor" for the Atech wireless weather station).

Ported from rtl_433 src/devices/atech_ws308.c (GPL-2.0-or-later), Copyright (C) 2020 Marc Prieur, Copyright (C) 2021
Christian W. Zuckschwerdt.

28 bit, PWM encoded as PCM RZ 1600us/1832us, PCM-RZ to PWM coding: 10->0, 1110->1. Nibbles: sync or id (0x0c),
temperature sign, temperature BCD hundreds, tenths, units, checksum (XOR even parity of all nibbles).
"""
from ..bit_util import f32, xor_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_RZ)
from ..output import data_make
from ..registry import device


def pwm_decode(bits, bit_len, out, out_len):
    pos = 0
    cnt = 0
    for i in range(bit_len):
        if bits[i // 8] & (1 << (7 - (i % 8))):
            cnt += 1  # count 1's
        else:
            # decide at 0: 10->0, 1110->1, otherwise error
            if pos % 8 == 0:
                out[pos // 8] = 0
            if cnt == 1:
                pos += 1  # add a zero
            elif cnt == 3:
                out[pos // 8] |= 1 << (7 - (pos % 8))  # add a one
                pos += 1
            else:
                break
            if pos >= out_len:
                break
            cnt = 0
    return pos


@device(key="atech_ws308", name="Atech-WS308 temperature sensor", modulation=OOK_PULSE_RZ, short_width=1600,
        long_width=1832, gap_limit=2500, reset_limit=9000, fields=["model", "id", "temperature_C", "mic"])
def atech_ws308_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 2:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[1] < 58:
        return DECODE_ABORT_LENGTH

    b = bytearray(5)  # 28 bit
    length = pwm_decode(bitbuffer.bb[1], bitbuffer.bits_per_row[1], b, 32)
    if length < 28:
        return DECODE_ABORT_LENGTH

    # check even nibble parity
    chk = xor_bytes(b, 3)
    chk = ((chk ^ b[3]) >> 4) ^ (chk & 0xf)  # fold nibbles
    if chk != 0:
        return DECODE_FAIL_MIC

    id_ = b[0]  # actually fixed 0x0c
    temp_raw = ((b[1] & 0xf) * 100) + ((b[2] >> 4) * 10) + (b[2] & 0xf)
    sign = -1 if (b[1] & 0x20) else 1
    temp_c = f32(sign * temp_raw * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Atech-WS308",
        "id", "Fixed ID", DATA_INT, id_,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "PARITY"))
    return 1
