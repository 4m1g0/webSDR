"""LightwaveRF protocol.

Ported from rtl_433 src/devices/lightwave_rf.c (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark.

Stub for decoding test data only. Reference: https://wiki.somakeit.org.uk/wiki/LightwaveRF_RF_Protocol
"""
from ..bitbuffer import bitrow_get_bit
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device

_NIBBLES = {0xF6: 0x0, 0xEE: 0x1, 0xED: 0x2, 0xEB: 0x3, 0xDE: 0x4, 0xDD: 0x5, 0xDB: 0x6, 0xBE: 0x7, 0xBD: 0x8,
            0xBB: 0x9, 0xB7: 0xA, 0x7E: 0xB, 0x7D: 0xC, 0x7B: 0xD, 0x77: 0xE, 0x6F: 0xF}


def lightwave_rf_nibble_from_byte(b):
    """Decode a nibble from byte value, -1 if invalid."""
    return _NIBBLES.get(b, -1)


@device(key="lightwave_rf", name="LightwaveRF", modulation=OOK_PULSE_PPM, short_width=250, long_width=1250,
        reset_limit=1500, disabled=1, fields=["model", "id", "subunit", "command", "parameter"])
def lightwave_rf_callback(decoder, bitbuffer):
    # Transmitted pulses are always 72; the delimiting "1" is not demodulated, thus expected length is 71
    if bitbuffer.bits_per_row[0] != 71 or bitbuffer.num_rows != 1:
        return DECODE_ABORT_LENGTH
    # Polarity is inverted
    bitbuffer.invert()
    # Expand all "0" to "10" (bit stuffing), row_in = 0, row_out = 1
    bitbuffer.add_row()
    for n in range(bitbuffer.bits_per_row[0]):
        if bitrow_get_bit(bitbuffer.bb[0], n):
            bitbuffer.add_bit(1)
        else:
            bitbuffer.add_bit(1)
            bitbuffer.add_bit(0)
    # Due to encoding there will be two "0"s per byte, thus message grows to 91 bits
    if bitbuffer.bits_per_row[1] != 91:
        return DECODE_ABORT_LENGTH
    # Check initial delimiter bit is "1"
    bit_idx = 0
    delimiter_bit = bitrow_get_bit(bitbuffer.bb[1], bit_idx)
    bit_idx += 1
    if delimiter_bit == 0:
        return DECODE_ABORT_EARLY  # Decode error
    # Strip delimiter bits, row_in = 1, row_out = 2
    bitbuffer.add_row()
    for _ in range(10):  # We have 10 bytes
        delimiter_bit = bitrow_get_bit(bitbuffer.bb[1], bit_idx)
        bit_idx += 1
        if delimiter_bit == 0:
            return DECODE_ABORT_EARLY  # Decode error
        for _ in range(8):
            bitbuffer.add_bit(bitrow_get_bit(bitbuffer.bb[1], bit_idx))
            bit_idx += 1
    # Decode bytes to nibbles, row_in = 2, row_out = 3
    bitbuffer.add_row()
    for n in range(10):  # We have 10 bytes/nibbles
        nibble = lightwave_rf_nibble_from_byte(bitbuffer.bb[2][n])
        if nibble < 0:
            decoder.log_bitbuffer(1, "lightwave_rf_callback", bitbuffer, "Nibble decode error %X, idx: %u" % (bitbuffer.bb[2][n], n))
            return DECODE_FAIL_SANITY  # Decode error
        for m in range(4):  # Add nibble one bit at a time...
            bitbuffer.add_bit((nibble & (8 >> m)) >> (3 - m))
    # Decoded nibbles are in row 3
    r3 = bitbuffer.bb[3]
    id_ = r3[2] << 16 | r3[3] << 8 | r3[4]
    subunit = (r3[1] & 0xF0) >> 4
    command = r3[1] & 0x0F
    parameter = r3[0]
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Lightwave-RF",
        "id", "", DATA_FORMAT, "%06x", DATA_INT, id_,
        "subunit", "", DATA_INT, subunit,
        "command", "", DATA_INT, command,
        "parameter", "", DATA_INT, parameter))
    return 1
