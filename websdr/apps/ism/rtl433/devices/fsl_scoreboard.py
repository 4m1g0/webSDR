"""FSL Cricket Scoreboard Controller.

Ported from rtl_433 src/devices/fsl_scoreboard.c (GPL-2.0-or-later), Copyright (C) 2026 David Woodhouse
<dwmw2@infradead.org>.

FSK PCM with Manchester-encoded data. A 38 bit alternating preamble, then 10 repeated 72 bit blocks: 3 bit sync (111),
32 Manchester-coded bits (nybbles ``3 F 2 H 1 T 0 U``), postamble.
"""
from ..bitbuffer import BitBuffer
from ..constants import DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


@device(key="fsl_scoreboard", name="FSL Cricket Scoreboard Controller", modulation=FSK_PULSE_PCM, short_width=528,
        long_width=528, reset_limit=3000, fields=["model", "id", "value"])
def fsl_scoreboard_decode(decoder, bitbuffer):
    preamble = bytes([0xaa, 0xaa, 0xaa, 0xaa])  # 32 bits of a 38-bit alternating preamble
    sync = bytes([0xe0])  # 111
    b = bytearray(4)

    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] < 700:
            continue

        preamble_pos = bitbuffer.search(row, 0, preamble, 32)
        if preamble_pos + 38 + 72 >= bitbuffer.bits_per_row[row]:
            continue

        # We expect ten blocks, but we only need one good one
        block_pos = preamble_pos + 38
        while block_pos + 72 < bitbuffer.bits_per_row[row]:
            this_pos = block_pos
            block_pos += 72
            # Verify 111 sync at expected position
            if bitbuffer.search(row, this_pos, sync, 3) != this_pos:
                continue

            # Manchester data starts after 3-bit sync
            data_start = this_pos + 3

            decoded = BitBuffer()
            bitbuffer.manchester_decode(row, data_start, decoded, 32)
            if decoded.bits_per_row[0] < 32:
                continue

            decoded.extract_bytes(0, 0, b, 32)

            pos3 = b[0] >> 4
            field_id = b[0] & 0xf
            pos2 = b[1] >> 4
            hundreds = b[1] & 0xf
            pos1 = b[2] >> 4
            tens = b[2] & 0xf
            pos0 = b[3] >> 4
            units = b[3] & 0xf

            # Validate position markers (3, 2, 1, 0)
            if pos3 != 0x3 or pos2 != 0x2 or pos1 != 0x1 or pos0 != 0x0:
                continue

            value = 0
            if hundreds != 0xf:
                value += hundreds * 100
            if tens != 0xf:
                value += tens * 10
            if units != 0xf:
                value += units

            decoder.output_data(data_make(
                "model", "", DATA_STRING, "FSL-Scoreboard",
                "id", "Field", DATA_INT, field_id,
                "value", "Value", DATA_INT, value))
            return 1
    return DECODE_ABORT_EARLY
