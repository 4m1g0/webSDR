"""Govee Pool/Spa Thermometer H5310.

Ported from rtl_433 src/devices/govee_h5310.c (GPL-2.0-or-later), Copyright (C) 2026 Paul Antaki (Pablo1).

Same FSK PCM framing as the Govee H5059 (sync ``2c 4c 4a``, XOR key, CRC-16/AUG-CCITT). Handles the temperature-update
(LL=0x10), periodic-update (LL=0x3d) and status-reply (LL=0x1f) frames; T_C = (raw - 33168) / 10.
"""
from ..bit_util import crc16, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

GOVEE_H5310_SYNC_LEN = 3
GOVEE_H5310_MIN_FRAME = 7
GOVEE_H5310_MAX_FRAME = 128
GOVEE_H5310_KEY_LEN = 128

GOVEE_H5310_CRC_POLY = 0x1021
GOVEE_H5310_CRC_INIT = 0x1d0f

GOVEE_H5310_MARKER_OFFSET = 0
GOVEE_H5310_ID_OFFSET = 1

# Temperature-update frame: outer length LL = 0x10, decrypts to a 13-byte payload.
GOVEE_H5310_TEMP_OUTER_LEN = 0x10
GOVEE_H5310_TEMP_DECRYPTED_LEN = 13
GOVEE_H5310_TEMP_MARKER = 0x11
GOVEE_H5310_TEMP_BATTERY_OFFSET = 6
GOVEE_H5310_TEMP_LO_OFFSET = 7
GOVEE_H5310_TEMP_HI_OFFSET = 8

# Periodic-update frame: outer length LL = 0x3d, decrypts to a 58-byte payload.
GOVEE_H5310_PERIODIC_OUTER_LEN = 0x3d
GOVEE_H5310_PERIODIC_DECRYPTED_LEN = 58
GOVEE_H5310_PERIODIC_MARKER = 0x1b
GOVEE_H5310_PERIODIC_BATTERY_OFFSET = 5
GOVEE_H5310_PERIODIC_LO_OFFSET = 6
GOVEE_H5310_PERIODIC_HI_OFFSET = 7

# Status-reply frame: outer length LL = 0x1f, decrypts to a 28-byte payload.
GOVEE_H5310_STATUS_OUTER_LEN = 0x1f
GOVEE_H5310_STATUS_DECRYPTED_LEN = 28
GOVEE_H5310_STATUS_MARKER = 0x71
GOVEE_H5310_STATUS_BATTERY_OFFSET = 5
GOVEE_H5310_STATUS_LO_OFFSET = 6
GOVEE_H5310_STATUS_HI_OFFSET = 7

# T_C = (raw - OFFSET) / SLOPE; raw is little-endian u16.
GOVEE_H5310_TEMP_SLOPE = 10.0
GOVEE_H5310_TEMP_OFFSET = 33168

# Plausible range for a pool/spa/ambient thermometer (C ``float`` constants).
GOVEE_H5310_TEMP_MIN_C = -20.0
GOVEE_H5310_TEMP_MAX_C = 60.0

_SYNC = bytes([0x2c, 0x4c, 0x4a])
_SYNC_SKEW1 = bytes([0x16, 0x26, 0x25])
_KEY = (b"s6amyEvO8UslCY0eZjgc2S6APCVLgLxzFvL2Z5GWPW7fKVjy2oAU6uiKU3lZCHm62VYQQuCtgxzPgGd8UDRPVZpDRAsh5EdYq1E4j4mor"
        b"J3vd6tWx8BiWOLDc2I8wKUK")


@device(key="govee_h5310", name="Govee Pool/Spa Thermometer H5310", modulation=FSK_PULSE_PCM, short_width=100,
        long_width=100, reset_limit=2000,
        fields=["model", "id", "id_wire", "event", "battery_ok", "battery_pct", "temperature_C", "mic"])
def govee_h5310_decode(decoder, bitbuffer):
    frame = bytearray(GOVEE_H5310_MAX_FRAME)

    row = -1
    sync_pos = 0

    # Stage 1: find a row that contains either the native sync or the known skewed sync.
    for r in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[r] < 8 * GOVEE_H5310_MIN_FRAME:
            continue

        pos = bitbuffer.search(r, 0, _SYNC, GOVEE_H5310_SYNC_LEN * 8)
        if pos < bitbuffer.bits_per_row[r]:
            row = r
            sync_pos = pos
            break

        # bytes can arrive shifted by one bit, turning 2c 4c 4a into 16 26 25.
        skew_pos = bitbuffer.search(r, 0, _SYNC_SKEW1, GOVEE_H5310_SYNC_LEN * 8)
        if skew_pos < bitbuffer.bits_per_row[r]:
            row = r
            sync_pos = skew_pos + 1
            break

    if row < 0:
        return DECODE_ABORT_EARLY

    # Stage 2: validate envelope and reject malformed messages before payload parsing.
    sync_pos += GOVEE_H5310_SYNC_LEN * 8

    bits_after_sync = bitbuffer.bits_per_row[row] - sync_pos
    if bits_after_sync < 8 * 4:
        return DECODE_ABORT_LENGTH

    bytes_after_sync = bits_after_sync // 8
    if bytes_after_sync > GOVEE_H5310_MAX_FRAME:
        bytes_after_sync = GOVEE_H5310_MAX_FRAME

    bitbuffer.extract_bytes(row, sync_pos, frame, bytes_after_sync * 8)

    outer_len = frame[0]

    is_temp_frame = outer_len == GOVEE_H5310_TEMP_OUTER_LEN
    is_periodic_frame = outer_len == GOVEE_H5310_PERIODIC_OUTER_LEN
    is_status_frame = outer_len == GOVEE_H5310_STATUS_OUTER_LEN
    # Only these three frame types have a fixed outer length we recognize; ignore all others.
    if not is_temp_frame and not is_periodic_frame and not is_status_frame:
        return DECODE_ABORT_EARLY

    if bytes_after_sync < 1 + outer_len:
        return DECODE_ABORT_LENGTH

    seed = frame[1]
    enc_len = outer_len - 3
    crc_offs = 2 + enc_len

    crc_calc = crc16(frame[2:], enc_len, GOVEE_H5310_CRC_POLY, GOVEE_H5310_CRC_INIT)
    crc_recv = (frame[crc_offs] << 8) | frame[crc_offs + 1]
    if crc_calc != crc_recv:
        return DECODE_FAIL_MIC

    dec = bytearray(GOVEE_H5310_MAX_FRAME)
    for i in range(enc_len):
        dec[i] = frame[2 + i] ^ _KEY[(i + seed) % GOVEE_H5310_KEY_LEN]

    # A CRC-valid frame should carry the marker matching its outer length.
    if is_temp_frame:
        expected_marker = GOVEE_H5310_TEMP_MARKER
    elif is_periodic_frame:
        expected_marker = GOVEE_H5310_PERIODIC_MARKER
    else:
        expected_marker = GOVEE_H5310_STATUS_MARKER
    if dec[GOVEE_H5310_MARKER_OFFSET] != expected_marker:
        return DECODE_ABORT_EARLY

    o = GOVEE_H5310_ID_OFFSET
    id_wire = (dec[o] << 24) | (dec[o + 1] << 16) | (dec[o + 2] << 8) | dec[o + 3]
    id_ = ((id_wire & 0xffff) << 16) | ((id_wire >> 16) & 0xffff)
    id_str = "%08x" % id_
    id_wire_str = "%08x" % id_wire

    if is_temp_frame:
        battery_pct = dec[GOVEE_H5310_TEMP_BATTERY_OFFSET]
        raw = dec[GOVEE_H5310_TEMP_LO_OFFSET] | (dec[GOVEE_H5310_TEMP_HI_OFFSET] << 8)
        event = "Temperature Update"
    elif is_periodic_frame:
        battery_pct = dec[GOVEE_H5310_PERIODIC_BATTERY_OFFSET]
        raw = dec[GOVEE_H5310_PERIODIC_LO_OFFSET] | (dec[GOVEE_H5310_PERIODIC_HI_OFFSET] << 8)
        event = "Periodic Update"
    else:
        # dec[8-9] is the constant pair 0xcc 0xff in genuine H5310 status frames (H5112 carries sensor data there).
        if dec[8] != 0xcc or dec[9] != 0xff:
            return DECODE_ABORT_EARLY
        battery_pct = dec[GOVEE_H5310_STATUS_BATTERY_OFFSET]
        raw = dec[GOVEE_H5310_STATUS_LO_OFFSET] | (dec[GOVEE_H5310_STATUS_HI_OFFSET] << 8)
        event = "Status"

    temperature_c = f32((f32(raw) - GOVEE_H5310_TEMP_OFFSET) / GOVEE_H5310_TEMP_SLOPE)

    if temperature_c < f32(GOVEE_H5310_TEMP_MIN_C) or temperature_c > f32(GOVEE_H5310_TEMP_MAX_C):
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Govee-H5310",
        "id", "", DATA_STRING, id_str,
        "id_wire", "", DATA_STRING, id_wire_str,
        "event", "", DATA_STRING, event,
        "battery_ok", "Battery", DATA_INT, int(battery_pct > 0),
        "battery_pct", "Battery", DATA_INT, battery_pct,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature_c,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
