"""Cellular Tracking Technologies (CTT) LifeTag / PowerTag / HybridTag.

Ported from rtl_433 src/devices/ctt_life_power_hybrid.c (GPL-2.0-or-later), Copyright (C) 2025 Jonathan Caicedo <jonathan@jcaicedo.com>.

FSK 25 kbps on 434 MHz: preamble, sync 0xD3 0x91, 20 bit tag ID encoded into 4 bytes (5 bits per byte, 32 entry
dictionary), SMBus CRC-8 over the 4 ID bytes.
"""
from ..bit_util import crc8
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

_SYNC = bytes([0xD3, 0x91])
_MOTUS_CODE = (
    0x00, 0x07, 0x19, 0x1E, 0x2A, 0x2D, 0x33, 0x34,
    0x4B, 0x4C, 0x52, 0x55, 0x61, 0x66, 0x78, 0x7F,
    0x80, 0x87, 0x99, 0x9E, 0xAA, 0xAD, 0xB3, 0xB4,
    0xCB, 0xCC, 0xD2, 0xD5, 0xE1, 0xE6, 0xF8, 0xFF)


def byte_in_motus_code(b):
    """Check if a byte is in motus_code."""
    return b in _MOTUS_CODE


@device(key="ctt_life_power_hybrid", name="Cellular Tracking Technologies LifeTag/PowerTag/HybridTag",
        modulation=FSK_PULSE_PCM, short_width=40, long_width=40, reset_limit=500, disabled=0,
        fields=["model", "id", "valid_motus", "mic"])
def ctt_decode(decoder, bitbuffer):
    events = 0
    saw_bad_crc = False

    # Expect at least sync + payload (56 bits), but allow extra (e.g., preamble)
    min_bits = 56

    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] < min_bits:
            continue  # DECODE_ABORT_LENGTH?

        # Search for sync (allow 0 bit errors initially; increase to 2 for noisy signals)
        sync_pos = bitbuffer.search(row, 0, _SYNC, 16)  # 2 bytes = 16 bits
        if sync_pos >= bitbuffer.bits_per_row[row]:
            continue  # DECODE_ABORT_EARLY?

        # Ensure enough bits after sync for ID (4B) + CRC (1B) = 40 bits
        if sync_pos + 16 + 40 > bitbuffer.bits_per_row[row]:
            continue  # DECODE_ABORT_EARLY?

        # Extract 5 bytes after sync
        payload = bytearray(5)
        bitbuffer.extract_bytes(row, sync_pos + 16, payload, 40)

        # SMBus CRC-8 over the 4 encoded ID bytes.
        calc_crc = crc8(payload, 4, 0x07, 0x00)
        if calc_crc != payload[4]:
            decoder.logf(2, "ctt_decode", "CRC fail (calc 0x%02X != rx 0x%02X)", calc_crc, payload[4])
            saw_bad_crc = True
            continue

        id_ = (payload[0] << 24) | (payload[1] << 16) | (payload[2] << 8) | payload[3]

        # Check if all 4 ID bytes are in the Motus code dictionary; indicates a Motus-registered tag
        motus_tag = int(all(byte_in_motus_code(payload[i]) for i in range(4)))

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "CTT-Tag",
            "id", "Tag ID", DATA_FORMAT, "0x%08X", DATA_INT, id_,
            "valid_motus", "Valid Motus tag", DATA_INT, motus_tag,
            "mic", "Integrity", DATA_STRING, "CRC"))
        events += 1

    if events > 0:
        return events
    return DECODE_FAIL_MIC if saw_bad_crc else 0
