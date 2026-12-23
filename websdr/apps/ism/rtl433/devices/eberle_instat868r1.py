"""Eberle Instat 868r1 floor heating thermostat remote (FSK, differential Manchester).

Ported from rtl_433 src/devices/eberle_instat868r1.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

82 raw bits: 30 bit fixed preamble + 52 bit differential Manchester "code part" decoding to 25 bits (a fixed bit and
24 data bits = 6 nibbles). Checksum: sum of the 6 LSB-first nibbles is 0xb (mod 16). ID/action/data: Gray-decoded and
complemented nibbles (III A D C). reset_limit is a guess in the original as well.
"""
from ..bitbuffer import BitBuffer, bitrow_get_bit
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

# 30 bit fixed preamble, see file header.
PREAMBLE_PATTERN = bytes([0x00, 0x0f, 0xe0, 0x30])


def nibble_lsb_first(bitrow, bit_offset):
    val = 0
    for i in range(4):
        if bitrow_get_bit(bitrow, bit_offset + i):
            val |= (1 << i)
    return val


@device(key="eberle_instat868r1", name="Eberle Instat 868r1 floor heating thermostat remote",
        modulation=FSK_PULSE_PCM, short_width=400, long_width=400, reset_limit=8000,
        fields=["model", "id", "command", "action_code", "data", "mic"])
def eberle_instat868r1_decode(decoder, bitbuffer):
    row = 0  # we expect a single row only
    if bitbuffer.num_rows != 1 or bitbuffer.bits_per_row[row] < 30 + 50:
        return DECODE_ABORT_LENGTH

    row_len = bitbuffer.bits_per_row[row]
    search_start = 0
    decoded = BitBuffer()
    mic_ok = 0

    while search_start + 30 + 50 <= row_len:
        pos = bitbuffer.search(row, search_start, PREAMBLE_PATTERN, 30)
        if pos + 30 + 50 > row_len:
            break

        bitbuffer.differential_manchester_decode(row, pos + 30, decoded, 25)
        if decoded.bits_per_row[0] < 25:
            search_start = pos + 30 + 1  # look for a further repeat past this preamble
            continue

        b = decoded.bb[0]

        # Checksum: sum of the 6 data nibbles, each read LSB-first, is always 0xb (mod 16).
        checksum = 0
        for n in range(6):
            checksum += nibble_lsb_first(b, 1 + n * 4)
        if (checksum & 0xf) != 0xb:
            search_start = pos + 30 + 1  # look for a further repeat past this preamble
            continue

        mic_ok = 1
        break  # only decode the first bitstream that validates the checksum

    if not mic_ok:
        return DECODE_FAIL_MIC

    b = decoded.bb[0]

    # Gray-decode (cumulative XOR) then complement the 24 data bits for the logical fields.
    gray_bits = [0] * 24
    prev = bitrow_get_bit(b, 1)
    gray_bits[0] = int(not prev)
    for i in range(1, 24):
        prev ^= bitrow_get_bit(b, 1 + i)
        gray_bits[i] = int(not prev)

    nibble = [0] * 6
    for n in range(6):
        val = 0
        for i in range(4):
            val = (val << 1) | gray_bits[n * 4 + i]
        nibble[n] = val

    id_ = (nibble[0] << 8) | (nibble[1] << 4) | nibble[2]
    action = nibble[3]
    data = nibble[4]

    command = "Unknown"
    id_odd = id_ & 1
    if action == (0x3 if id_odd else 0xc):
        command = "Learn"
    elif action == (0xb if id_odd else 0x4):
        command = "Reset"
    elif action == (0xe if id_odd else 0x1):
        command = "On"
    elif action == (0x5 if id_odd else 0xa):
        command = "Off"

    data_out = data_make(
        "model", "", DATA_STRING, "Eberle-Instat868r1",
        "id", "", DATA_FORMAT, "%03x", DATA_INT, id_,
        "command", "Command", DATA_STRING, command,
        "action_code", "Action Code", DATA_FORMAT, "%01x", DATA_INT, action,
        "data", "Data", DATA_FORMAT, "%01x", DATA_INT, data,
        "mic", "Integrity", DATA_STRING, "CHECKSUM",
        None)
    decoder.output_data(data_out)
    return 1
