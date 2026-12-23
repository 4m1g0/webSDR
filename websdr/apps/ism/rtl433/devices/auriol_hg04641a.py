"""Auriol HG04641A temperature station (Lidl, IAN 307350).

Ported from rtl_433 src/devices/auriol_hg04641a.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

OOK, PPM: fixed ~510 us pulse, ~980 us gap for a 0-bit or ~1976 us for a 1-bit. The same 36-bit message is repeated 4
times. Data layout (nibbles) ``II II F TTT C``: 16 bit id, 4 bit flags (0x8 = battery low), 12 bit two's complement
temperature x10, 4 bit checksum (sum of the preceding 8 nibbles, mod 16).
"""
from ..bit_util import f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="auriol_hg04641a", name="Auriol HG04641A temperature station", modulation=OOK_PULSE_PPM, short_width=980,
        long_width=1976, gap_limit=2500, reset_limit=5000,
        fields=["model", "id", "battery_ok", "temperature_C", "mic"])
def auriol_hg04641a_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(2, 36)
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] < 36:
        return DECODE_ABORT_LENGTH

    b = bytearray(5)
    bitbuffer.extract_bytes(row, 0, b, 36)
    b[4] >>= 4  # only the top nibble of the 5th byte is real (36 bits = 9 nibbles)

    total = ((b[0] >> 4) + (b[0] & 0xf) + (b[1] >> 4) + (b[1] & 0xf)
             + (b[2] >> 4) + (b[2] & 0xf) + (b[3] >> 4) + (b[3] & 0xf))
    if (total & 0xf) != b[4]:
        return DECODE_FAIL_MIC

    flags = b[2] >> 4
    # bits 1-2 are 0 in every real capture seen so far: a weak but free extra check
    if (flags & 0x6) != 0 or not (flags & 0x1):
        return DECODE_FAIL_SANITY
    battery_ok = int(not (flags & 0x8))

    id_ = (b[0] << 8) | b[1]
    temp_raw = s16(((b[2] & 0x0f) << 12) | (b[3] << 4))  # sign extend via top-aligned int16_t
    temp_decic = temp_raw >> 4  # signed, in units of 0.1 C
    # no plausible reading is anywhere near this range; catches random noise that passes the 4-bit checksum
    if temp_decic < -400 or temp_decic > 600:
        return DECODE_FAIL_SANITY
    temp_c = f32(temp_decic * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Auriol-HG04641A",
        "id", "", DATA_FORMAT, "%04x", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, battery_ok,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
