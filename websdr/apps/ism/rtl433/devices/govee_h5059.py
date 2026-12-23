"""Govee Water Leak Detector H5059 (also H5830).

Ported from rtl_433 src/devices/govee_h5059.c (GPL-2.0-or-later), Copyright (C) 2026 Reece Neff <reeceneff@gmail.com>.

FSK PCM, 100 us symbols. Sensor uplink frame: ``2C 4C 4A LL SS [ciphertext...] CC CC`` (LL outer length, SS XOR stream
start offset, CRC-16/AUG-CCITT poly 0x1021 init 0x1d0f). The payload is XOR-ed with a fixed 128 byte key stream.
Decrypted payload layout: class(1) id(4) time(4) product(1) ?(1) battery(1) rssi(1) subtype(1) top(1) bottom(1) ?(1)
alarm(1)...
"""
from ..bit_util import crc16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

GOVEE_H5059_SYNC_LEN = 3
GOVEE_H5059_MIN_FRAME = 7
GOVEE_H5059_MAX_FRAME = 128
GOVEE_H5059_KEY_LEN = 128

GOVEE_H5059_MIN_DECRYPTED_LEN = 19

GOVEE_H5059_CRC_POLY = 0x1021
GOVEE_H5059_CRC_INIT = 0x1d0f

GOVEE_H5059_MSG_CLASS_OFFSET = 0
GOVEE_H5059_ID_OFFSET = 1
GOVEE_H5059_PRODUCT_OFFSET = 9
GOVEE_H5059_BATTERY_OFFSET = 11
GOVEE_H5059_SUBTYPE_OFFSET = 13
GOVEE_H5059_LEAK_TOP_OFFSET = 14
GOVEE_H5059_LEAK_BOTTOM_OFFSET = 15
GOVEE_H5059_LEAK_ALARM_OFFSET = 17

GOVEE_H5059_LEAK_FLAG_ACTIVE = 0x01

GOVEE_H5059_MSG_CLASS_TELEMETRY = 0x11
GOVEE_H5059_MSG_CLASS_PAIRING = 0x01
GOVEE_H5059_MSG_CLASS_OTHER = 0x02

GOVEE_H5059_SUBTYPE_POWER_ON = 0x00
GOVEE_H5059_SUBTYPE_BUTTON = 0x05
GOVEE_H5059_SUBTYPE_LEAK = 0x06
GOVEE_H5059_SUBTYPE_POST_ALARM = 0x07

GOVEE_H5059_PRODUCT_H5830 = 0x13

_SYNC = bytes([0x2c, 0x4c, 0x4a])
_SYNC_SKEW1 = bytes([0x16, 0x26, 0x25])
_KEY = (b"s6amyEvO8UslCY0eZjgc2S6APCVLgLxzFvL2Z5GWPW7fKVjy2oAU6uiKU3lZCHm62VYQQuCtgxzPgGd8UDRPVZpDRAsh5EdYq1E4j4mor"
        b"J3vd6tWx8BiWOLDc2I8wKUK")

GOVEE_H5059_LEAK_UNKNOWN = -1
GOVEE_H5059_LEAK_DRY = 0
GOVEE_H5059_LEAK_WET = 1


@device(key="govee_h5059", name="Govee Water Leak Detector H5059", modulation=FSK_PULSE_PCM, short_width=100,
        long_width=100, reset_limit=2000, priority=10,
        fields=["model", "id", "id_wire", "event", "msg_class", "subtype", "detect_wet", "leak_top", "leak_bottom",
                "battery_ok", "battery_pct", "mic"])
def govee_h5059_decode(decoder, bitbuffer):
    frame = bytearray(GOVEE_H5059_MAX_FRAME)

    row = -1
    sync_pos = 0

    # Stage 1: find a row that contains either the native sync or the known skewed sync.
    for r in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[r] < 8 * GOVEE_H5059_MIN_FRAME:
            continue

        pos = bitbuffer.search(r, 0, _SYNC, GOVEE_H5059_SYNC_LEN * 8)
        if pos < bitbuffer.bits_per_row[r]:
            row = r
            sync_pos = pos
            break

        # The device preamble is MSB-first; depending on demod lock, bytes can arrive shifted by one bit,
        # turning 2c 4c 4a into 16 26 25.
        skew_pos = bitbuffer.search(r, 0, _SYNC_SKEW1, GOVEE_H5059_SYNC_LEN * 8)
        if skew_pos < bitbuffer.bits_per_row[r]:
            row = r
            sync_pos = skew_pos + 1
            break

    if row < 0:
        return DECODE_ABORT_EARLY

    # Stage 2: validate envelope and reject malformed messages before payload parsing.
    sync_pos += GOVEE_H5059_SYNC_LEN * 8

    bits_after_sync = bitbuffer.bits_per_row[row] - sync_pos
    if bits_after_sync < 8 * 4:
        return DECODE_ABORT_LENGTH

    bytes_after_sync = bits_after_sync // 8
    if bytes_after_sync > GOVEE_H5059_MAX_FRAME:
        bytes_after_sync = GOVEE_H5059_MAX_FRAME

    bitbuffer.extract_bytes(row, sync_pos, frame, bytes_after_sync * 8)

    outer_len = frame[0]
    if outer_len < 4 or outer_len > GOVEE_H5059_MAX_FRAME - 1:
        return DECODE_FAIL_SANITY

    if bytes_after_sync < 1 + outer_len:
        return DECODE_ABORT_LENGTH

    seed = frame[1]
    enc_len = outer_len - 3
    crc_offs = 2 + enc_len

    if enc_len < 8 or enc_len > 64:
        return DECODE_FAIL_SANITY

    crc_calc = crc16(frame[2:], enc_len, GOVEE_H5059_CRC_POLY, GOVEE_H5059_CRC_INIT)
    crc_recv = (frame[crc_offs] << 8) | frame[crc_offs + 1]
    if crc_calc != crc_recv:
        return DECODE_FAIL_MIC

    dec = bytearray(64)
    for i in range(enc_len):
        dec[i] = frame[2 + i] ^ _KEY[(i + seed) % GOVEE_H5059_KEY_LEN]

    if enc_len < GOVEE_H5059_MIN_DECRYPTED_LEN:
        return DECODE_FAIL_SANITY

    msg_class = dec[GOVEE_H5059_MSG_CLASS_OFFSET]
    id_wire = ((dec[GOVEE_H5059_ID_OFFSET] << 24) | (dec[GOVEE_H5059_ID_OFFSET + 1] << 16)
               | (dec[GOVEE_H5059_ID_OFFSET + 2] << 8) | dec[GOVEE_H5059_ID_OFFSET + 3])
    # The app-facing/canonical ID uses swapped 16-bit words relative to wire order.
    id_ = ((id_wire & 0xffff) << 16) | ((id_wire >> 16) & 0xffff)
    id_str = "%08x" % id_
    id_wire_str = "%08x" % id_wire

    subtype = dec[GOVEE_H5059_SUBTYPE_OFFSET] if enc_len > GOVEE_H5059_SUBTYPE_OFFSET else -1
    leak_top = dec[GOVEE_H5059_LEAK_TOP_OFFSET] if enc_len > GOVEE_H5059_LEAK_TOP_OFFSET else -1
    leak_bottom = dec[GOVEE_H5059_LEAK_BOTTOM_OFFSET] if enc_len > GOVEE_H5059_LEAK_BOTTOM_OFFSET else -1
    leak_alarm = dec[GOVEE_H5059_LEAK_ALARM_OFFSET] if enc_len > GOVEE_H5059_LEAK_ALARM_OFFSET else -1
    leak_status = GOVEE_H5059_LEAK_UNKNOWN
    battery_pct = -1
    is_h5830 = 0

    event = "Unknown"
    if msg_class == GOVEE_H5059_MSG_CLASS_TELEMETRY:
        event = "Telemetry"
        if dec[GOVEE_H5059_PRODUCT_OFFSET] == GOVEE_H5059_PRODUCT_H5830:
            is_h5830 = 1
        if dec[GOVEE_H5059_BATTERY_OFFSET] <= 100:
            battery_pct = dec[GOVEE_H5059_BATTERY_OFFSET]
        if subtype == GOVEE_H5059_SUBTYPE_POWER_ON:
            event = "Power On"
        elif subtype == GOVEE_H5059_SUBTYPE_BUTTON:
            event = "Button Press"
            leak_status = GOVEE_H5059_LEAK_DRY
        elif (subtype == GOVEE_H5059_SUBTYPE_LEAK and leak_alarm != 0
              and (leak_top == GOVEE_H5059_LEAK_FLAG_ACTIVE or leak_bottom == GOVEE_H5059_LEAK_FLAG_ACTIVE)):
            event = "Water Leak"
            leak_status = GOVEE_H5059_LEAK_WET
        elif subtype == GOVEE_H5059_SUBTYPE_POST_ALARM:
            event = "Post Alarm"
    elif msg_class == GOVEE_H5059_MSG_CLASS_PAIRING:
        event = "Pairing"
    elif msg_class == GOVEE_H5059_MSG_CLASS_OTHER:
        event = "Class 0x02"
    else:
        return DECODE_ABORT_EARLY

    decoder.output_data(data_make(
        "model", "", DATA_COND, is_h5830, DATA_STRING, "Govee-H5830",
        "model", "", DATA_COND, not is_h5830, DATA_STRING, "Govee-H5059",
        "id", "", DATA_STRING, id_str,
        "id_wire", "", DATA_STRING, id_wire_str,
        "event", "", DATA_STRING, event,
        "msg_class", "", DATA_FORMAT, "0x%02x", DATA_INT, msg_class,
        "subtype", "", DATA_COND, subtype >= 0, DATA_FORMAT, "0x%02x", DATA_INT, subtype,
        "detect_wet", "", DATA_COND, leak_status >= 0, DATA_INT, leak_status,
        "leak_top", "", DATA_COND, leak_status == GOVEE_H5059_LEAK_WET, DATA_INT,
        int(leak_top == GOVEE_H5059_LEAK_FLAG_ACTIVE),
        "leak_bottom", "", DATA_COND, leak_status == GOVEE_H5059_LEAK_WET, DATA_INT,
        int(leak_bottom == GOVEE_H5059_LEAK_FLAG_ACTIVE),
        "battery_ok", "Battery level", DATA_COND, battery_pct >= 0, DATA_DOUBLE, battery_pct * 0.01,
        "battery_pct", "Battery level", DATA_COND, battery_pct >= 0, DATA_FORMAT, "%d %%", DATA_INT, battery_pct,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
