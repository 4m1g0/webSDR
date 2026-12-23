"""Opel Mokka Car Key.

Ported from rtl_433 src/devices/opel_mokka.c (GPL-2.0-or-later), Copyright (C) 2026 Vidar Madsen.

Presumably a HITAG AES 4A NCF29A1M transponder. Only extracts key id and event type (no decryption of the payload).
Each 268 bit frame after a preamble of 88 zeros: S iiiiiiiiiii ttttt cccc..(64 bit) E, sent twice.
"""
from ..bitbuffer import bitrow_hex
from ..constants import DATA_INT, DATA_STRING, FSK_PULSE_MANCHESTER_ZEROBIT
from ..output import data_make
from ..registry import device


@device(key="opel_mokka", name="Opel Mokka Car Key", modulation=FSK_PULSE_MANCHESTER_ZEROBIT, short_width=100,
        long_width=100, reset_limit=1000, fields=["model", "id", "event", "code"])
def opel_mokka_decode(decoder, bitbuffer):
    found = 0

    for i in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[i] != 268:
            continue  # Invalid length

        b = bitbuffer.bb[i]

        # Check for zero-filled preamble.
        if (b[0] or b[1] or b[2] or b[3] or b[4] or b[5] or b[6] or b[7] or b[8] or b[9] or b[10]):
            continue

        temp_id = bytearray(2)
        bitbuffer.extract_bytes(i, 90, temp_id, 11)
        key_id = (temp_id[0] << 3) | (temp_id[1] >> 5)

        # Payload is sent twice, so verify that ids match
        bitbuffer.extract_bytes(i, 90 + 12 * 8 + 1, temp_id, 11)
        check_id = (temp_id[0] << 3) | (temp_id[1] >> 5)
        if key_id != check_id:
            continue

        # An all-zero frame trivially passes the redundant-id check above and would be reported as a bogus id-0 key.
        if key_id == 0:
            continue

        event_type = ((b[12] & 0x07) << 2) | ((b[13] & 0xc0) >> 6)

        code = bytearray(8)
        bitbuffer.extract_bytes(i, 90 + 17, code, 64)
        code_str = bitrow_hex(code, 8 * 8)

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Opel-Mokka",
            "id", "", DATA_INT, key_id,
            "event", "", DATA_INT, event_type,
            "code", "", DATA_STRING, code_str))

        found += 1
    return found
