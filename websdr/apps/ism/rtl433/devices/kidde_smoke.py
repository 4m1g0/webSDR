"""Kidde RF-SM-DC wireless-interconnect smoke alarm (OOK, differential Manchester).

Ported from rtl_433 src/devices/kidde_smoke.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

Decoded (post-DMC) message is 25 bits:  0 IIIIIIII 01111111 JJJJJJJJ
- bit 0: fixed 0, framing/start bit.
- I: 8 bit "house code" (DIP switches), bit-reflected.
- middle byte: fixed 0x7f, used as a search anchor.
- J: the same reflected house code, XOR 0x80 (structural sanity check only, there is no real CRC).
The raw row starts with a non-DMC "de-sync" preamble of unknown length, so the DMC decode is retried from wherever
the previous attempt gave up.
"""
from ..bit_util import reverse8
from ..bitbuffer import BitBuffer, bitrow_get_bit
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="kidde_smoke", name="Kidde RF-SM-DC wireless-interconnect smoke alarm", modulation=OOK_PULSE_PCM,
        short_width=400, long_width=400, reset_limit=3000, disabled=1, fields=["model", "id"])
def kidde_smoke_decode(decoder, bitbuffer):
    row = 0  # we expect a single row only
    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[row] < 25 * 2:
        return DECODE_ABORT_LENGTH
    row_len = bitbuffer.bits_per_row[row]
    # retry the DMC decode past the de-sync preamble
    start = 0
    while start < row_len:
        decoded = BitBuffer()
        nxt = bitbuffer.differential_manchester_decode(row, start, decoded, 0)
        length = decoded.bits_per_row[0]
        start = nxt if nxt > start else start + 1  # always make progress
        if length < 25:
            continue
        b = decoded.bb[0]
        search_start = 9  # need 1 start bit + 8 id bits before the anchor
        while search_start + 16 <= length:
            pos = decoded.search(0, search_start, bytes([0x7f]), 8)
            if pos + 16 > length:
                break
            search_start = pos + 1
            if pos < 9:
                continue
            # sanity: the fixed start bit right before the ID must be 0.
            if bitrow_get_bit(b, pos - 9) != 0:
                continue
            id_refl = 0
            for i in range(8):
                id_refl = (id_refl << 1) | bitrow_get_bit(b, pos - 8 + i)
            id2_refl = 0
            for i in range(8):
                id2_refl = (id2_refl << 1) | bitrow_get_bit(b, pos + 8 + i)
            if id2_refl != (id_refl ^ 0x80):
                continue
            id_ = reverse8(id_refl)
            decoder.output_data(data_make(
                "model", "", DATA_STRING, "Kidde-Smoke",
                "id", "", DATA_FORMAT, "%02x", DATA_INT, id_))
            return 1
    return DECODE_FAIL_SANITY
