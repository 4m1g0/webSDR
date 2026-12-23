"""CED7000 Shot Timer, also CED8000 (disabled by default: no fixed id, no checksum).

Ported from rtl_433 src/devices/ced7000.c (GPL-2.0-or-later), Copyright (C) 2023 Pierros Papadeas <pierros@papadeas.gr>.

FSK_PCM, sync 0xaa4d5e, Manchester coded payload repeated 3 times.
"""
from ..bit_util import f32, reflect_nibbles
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

NUM_BITS_PREAMBLE = 32
NUM_BITS_DATA = 169
NUM_BITS_TOTAL = 201


@device(key="ced7000", name="CED7000 Shot Timer", modulation=FSK_PULSE_PCM, short_width=1300, long_width=1300,
        gap_limit=3500, reset_limit=9000, disabled=1, fields=["model", "id", "count", "final", "split"])
def ced7000_decode(decoder, bitbuffer):
    decoded = BitBuffer()
    bitpos = 0

    # Find row repeated at least twice
    row = bitbuffer.find_repeated_row(2, 6 * 16 + 3 * 8)
    if row < 0:
        return DECODE_ABORT_EARLY

    # Search for 24 bit sync pattern
    sync_pattern = bytes([0xaa, 0x4d, 0x5e])
    bitpos = bitbuffer.search(row, bitpos, sync_pattern, 24) + 24
    if bitpos >= bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_EARLY

    bitbuffer.invert()

    # Check and decode the Manchester bits
    ret = bitbuffer.manchester_decode(row, bitpos, decoded, NUM_BITS_DATA)
    if ret != NUM_BITS_TOTAL + 1:
        decoder.log(2, "ced7000_decode", "invalid Manchester data")
        return DECODE_FAIL_MIC

    # Get the decoded data fields
    b = decoded.bb[0]
    # Reverse the bit order per nibble
    reflect_nibbles(b, ret // 8)

    # Read the values
    id_ = (b[1] & 0xF) * 1000 + (b[1] >> 4) * 100 + (b[0] & 0xF) * 10 + (b[0] >> 4)
    count = (b[2] & 0xF) * 10 + (b[2] >> 4)
    # int + double terms stay double, the last term is a float
    final = f32(((b[5] >> 4) * 100 + (b[4] & 0xF) * 10 + (b[4] >> 4)) + (b[3] & 0xF) * 0.1
                + f32((b[3] >> 4) * f32(0.01)))
    split = f32(((b[7] & 0xF) * 100 + (b[7] >> 4) * 10 + (b[6] & 0xF)) + (b[6] >> 4) * 0.1
                + f32((b[5] & 0xF) * f32(0.01)))

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "CED7000",
        "id", "ID", DATA_FORMAT, "%04u", DATA_INT, id_,
        "count", "Shot Count", DATA_INT, count,
        "final", "Final Time", DATA_FORMAT, "%.2f s", DATA_DOUBLE, final,
        "split", "Split Time", DATA_FORMAT, "%.2f s", DATA_DOUBLE, split))
    return 1
