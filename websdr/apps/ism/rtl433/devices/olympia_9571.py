"""Decoder for Olympia Protect 9571 alarm system sensors.

Ported from rtl_433 src/devices/olympia_9571.c (GPL-2.0-or-later), Copyright (C) 2026 Paweł Łabuda.

FSK-PCM, 366 us bit width, preamble aa aa 2d d4 followed by a 48-bit payload:
NNNNNNNN NNNNNNNN NNNNNNNN XXXXIYYY WKZZTTTS CCCCCCCC (ID, markers 0x8/0x6, battery bits, device class, type, state,
checksum = sum of bytes 0-4).
"""
from ..bit_util import add_bytes
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

_KEYFOB_CMDS = {0x3: "Disarm", 0x4: "Arm Home + Siren", 0x5: "Arm Siren Only", 0x6: "Arm Home Only", 0x7: "SOS"}


@device(key="olympia_9571", name="Olympia Protect 9571 alarm system sensors", modulation=FSK_PULSE_PCM,
        short_width=366, long_width=366, reset_limit=5000,
        fields=["model", "subtype", "id", "state", "cmd", "cmd_id", "battery_ok", "mic"])
def olympia_9571_decode(decoder, bitbuffer):
    preamble = bytes([0xAA, 0x2D, 0xD4])
    b = bytearray(6)

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_LENGTH

    bit_offset = bitbuffer.search(0, 0, preamble, len(preamble) * 8)
    if bit_offset >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY
    bit_offset += len(preamble) * 8

    if bit_offset + len(b) * 8 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH
    bitbuffer.extract_bytes(0, bit_offset, b, len(b) * 8)

    id_ = (b[0] << 16) | (b[1] << 8) | b[2]
    marker_a = (b[3] >> 4) & 0x0f
    marker_b = b[3] & 0x07
    batt_weak = (b[4] >> 7) & 0x01
    batt_crit = (b[4] >> 6) & 0x01
    device_class = (b[4] >> 4) & 0x03
    sensor_type = (b[4] >> 1) & 0x07
    sensor_state = b[4] & 0x01

    if marker_a != 0x8 or marker_b != 0x6:
        decoder.log(1, "olympia_9571_decode", "marker mismatch")
        return DECODE_FAIL_SANITY

    if (add_bytes(b, 5) & 0xff) != b[5]:
        decoder.log_bitrow(1, "olympia_9571_decode", b, len(b) * 8, "Checksum error")
        return DECODE_FAIL_MIC

    subtype = None
    state = None
    cmd = None
    has_state = False
    has_cmd = False
    cmd_id = 0

    if device_class == 0x0:
        if sensor_type == 0x4:
            subtype = "Contact"
            state = "open" if sensor_state else "closed"
            has_state = True
        elif sensor_type == 0x7:
            subtype = "PIR-Motion"
            state = "motion" if sensor_state else "idle"
            has_state = True
    elif device_class == 0x1:
        subtype = "Keyfob"
        has_cmd = True
        cmd_id = sensor_type
        cmd = _KEYFOB_CMDS.get(cmd_id, "Unknown")

    if not subtype:
        decoder.logf(1, "olympia_9571_decode", "unknown device class/type")
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Olympia-9571",
        "subtype", "Device", DATA_STRING, subtype,
        "id", "ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "state", "State", DATA_COND, has_state, DATA_STRING, state if state else "",
        "cmd", "CMD", DATA_COND, has_cmd, DATA_STRING, cmd if cmd else "",
        "cmd_id", "CMD_ID", DATA_COND, has_cmd, DATA_INT, cmd_id,
        "battery_ok", "Battery", DATA_INT, int(not (batt_weak or batt_crit)),
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
