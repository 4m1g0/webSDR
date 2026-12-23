"""Govee Dual-Probe Thermometer H5112.

Ported from rtl_433 src/devices/govee_h5112.c (GPL-2.0-or-later), Copyright (C) 2026 Paul Antaki (Pablo1).

Based on the Govee H5059 decoder (same FSK PCM framing: sync ``2c 4c 4a``, 128 byte XOR key, CRC-16/AUG-CCITT).
Periodic report (msg_class 0x13, 57 byte payload) and triggered status response (msg_class 0x71, 28 byte payload).
dec[6..9] is a little-endian 32 bit word: probe 2 temperature (11 bits), probe 1 temperature (11 bits), humidity
(10 bits); temperature = count / 10 - 40 degrees C, humidity = count / 10 %.
"""
from ..bit_util import crc16, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_ary, data_array, data_make, data_str
from ..registry import device

GOVEE_H5112_SYNC_LEN = 3
GOVEE_H5112_MIN_FRAME = 7
GOVEE_H5112_MAX_FRAME = 128
GOVEE_H5112_KEY_LEN = 128

GOVEE_H5112_CRC_POLY = 0x1021
GOVEE_H5112_CRC_INIT = 0x1d0f

GOVEE_H5112_MSG_PERIODIC = 0x13       # autonomous periodic report (~10 min)
GOVEE_H5112_PERIODIC_DEC_LEN = 57
GOVEE_H5112_MSG_TRIGGERED = 0x71      # gateway-triggered status response
GOVEE_H5112_TRIGGERED_DEC_LEN = 28

# Minimum decrypted bytes needed to read all sensor fields (through dec[9]).
GOVEE_H5112_MIN_DEC = 10

GOVEE_H5112_MSG_CLASS_OFFSET = 0
GOVEE_H5112_ID_OFFSET = 1             # 4 bytes (big-endian wire order)
GOVEE_H5112_BATTERY_OFFSET = 5        # battery percent (0x64 = 100%)
GOVEE_H5112_SENSOR_OFFSET = 6         # 4-byte packed sensor word, dec[6..9]

GOVEE_H5112_FIELD_SCALE = 10.0        # counts per degree C, and per % RH (float in C)
GOVEE_H5112_TEMP_BIAS_C = 40.0        # degrees C added to zero-anchor the temp fields (float in C)
GOVEE_H5112_PROBE2_MASK = 0x7ff
GOVEE_H5112_PROBE1_SHIFT = 11
GOVEE_H5112_PROBE1_MASK = 0x7ff
GOVEE_H5112_HUMID_SHIFT = 22
GOVEE_H5112_HUMID_MASK = 0x3ff

# History buffer: dec[17-56], 10 x 4-byte records, oldest first.
GOVEE_H5112_HISTORY_OFFSET = 17
GOVEE_H5112_HISTORY_COUNT = 10

_SYNC = bytes([0x2c, 0x4c, 0x4a])
_SYNC_SKEW1 = bytes([0x16, 0x26, 0x25])
_KEY = (b"s6amyEvO8UslCY0eZjgc2S6APCVLgLxzFvL2Z5GWPW7fKVjy2oAU6uiKU3lZCHm62VYQQuCtgxzPgGd8UDRPVZpDRAsh5EdYq1E4j4mor"
        b"J3vd6tWx8BiWOLDc2I8wKUK")


@device(key="govee_h5112", name="Govee H5112 Dual-Probe Thermometer", modulation=FSK_PULSE_PCM, short_width=100,
        long_width=100, reset_limit=2000, priority=5,
        fields=["model", "id", "id_wire", "battery_ok", "battery_pct", "temperature_C", "temperature_2_C", "humidity",
                "temperature_C_history", "temperature_2_C_history", "humidity_history", "mic"])
def govee_h5112_decode(decoder, bitbuffer):
    frame = bytearray(GOVEE_H5112_MAX_FRAME)

    row = -1
    sync_pos = 0

    # Stage 1: find a row that contains either the native sync or the known skewed sync.
    for r in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[r] < 8 * GOVEE_H5112_MIN_FRAME:
            continue

        pos = bitbuffer.search(r, 0, _SYNC, GOVEE_H5112_SYNC_LEN * 8)
        if pos < bitbuffer.bits_per_row[r]:
            row = r
            sync_pos = pos
            break

        # bytes can arrive shifted by one bit, turning 2c 4c 4a into 16 26 25.
        skew_pos = bitbuffer.search(r, 0, _SYNC_SKEW1, GOVEE_H5112_SYNC_LEN * 8)
        if skew_pos < bitbuffer.bits_per_row[r]:
            row = r
            sync_pos = skew_pos + 1
            break

    if row < 0:
        return DECODE_ABORT_EARLY

    # Stage 2: validate envelope and reject malformed messages before payload parsing.
    sync_pos += GOVEE_H5112_SYNC_LEN * 8

    bits_after_sync = bitbuffer.bits_per_row[row] - sync_pos
    if bits_after_sync < 8 * 4:
        return DECODE_ABORT_LENGTH

    bytes_after_sync = bits_after_sync // 8
    if bytes_after_sync > GOVEE_H5112_MAX_FRAME:
        bytes_after_sync = GOVEE_H5112_MAX_FRAME

    bitbuffer.extract_bytes(row, sync_pos, frame, bytes_after_sync * 8)

    outer_len = frame[0]
    if outer_len < 4 or outer_len > GOVEE_H5112_MAX_FRAME - 1:
        return DECODE_FAIL_SANITY

    if bytes_after_sync < 1 + outer_len:
        return DECODE_ABORT_LENGTH

    seed = frame[1]
    enc_len = outer_len - 3
    crc_offs = 2 + enc_len

    if enc_len < GOVEE_H5112_MIN_DEC or enc_len > GOVEE_H5112_MAX_FRAME:
        return DECODE_ABORT_EARLY

    crc_calc = crc16(frame[2:], enc_len, GOVEE_H5112_CRC_POLY, GOVEE_H5112_CRC_INIT)
    crc_recv = (frame[crc_offs] << 8) | frame[crc_offs + 1]
    if crc_calc != crc_recv:
        return DECODE_FAIL_MIC

    dec = bytearray(GOVEE_H5112_MAX_FRAME)
    for i in range(enc_len):
        dec[i] = frame[2 + i] ^ _KEY[(i + seed) % GOVEE_H5112_KEY_LEN]

    msg_class = dec[GOVEE_H5112_MSG_CLASS_OFFSET]
    if msg_class != GOVEE_H5112_MSG_PERIODIC and msg_class != GOVEE_H5112_MSG_TRIGGERED:
        decoder.logf(1, "govee_h5112_decode", "unknown msg_class 0x%02x", msg_class)
        decoder.log_bitrow(1, "govee_h5112_decode", dec, enc_len * 8, "unknown frame dec[] bytes")
        return DECODE_ABORT_EARLY

    # Both recognized frame types have a fixed payload length.
    if ((msg_class == GOVEE_H5112_MSG_PERIODIC and enc_len != GOVEE_H5112_PERIODIC_DEC_LEN)
            or (msg_class == GOVEE_H5112_MSG_TRIGGERED and enc_len != GOVEE_H5112_TRIGGERED_DEC_LEN)):
        decoder.logf(1, "govee_h5112_decode", "msg_class 0x%02x with unexpected length %u", msg_class, enc_len)
        return DECODE_ABORT_EARLY

    id_wire = ((dec[GOVEE_H5112_ID_OFFSET] << 24) | (dec[GOVEE_H5112_ID_OFFSET + 1] << 16)
               | (dec[GOVEE_H5112_ID_OFFSET + 2] << 8) | dec[GOVEE_H5112_ID_OFFSET + 3])
    # Canonical ID: two 16-bit half-words swapped, matching govee_h5059/h5310.
    id_ = ((id_wire & 0xffff) << 16) | ((id_wire >> 16) & 0xffff)
    id_str = "%08x" % id_
    id_wire_str = "%08x" % id_wire

    battery_pct = dec[GOVEE_H5112_BATTERY_OFFSET]

    # Unpack the live sensor word (dec[6..9])
    o = GOVEE_H5112_SENSOR_OFFSET
    packed = dec[o] | (dec[o + 1] << 8) | (dec[o + 2] << 16) | (dec[o + 3] << 24)
    probe2_field = packed & GOVEE_H5112_PROBE2_MASK
    probe1_field = (packed >> GOVEE_H5112_PROBE1_SHIFT) & GOVEE_H5112_PROBE1_MASK
    humid_field = (packed >> GOVEE_H5112_HUMID_SHIFT) & GOVEE_H5112_HUMID_MASK
    scale = f32(GOVEE_H5112_FIELD_SCALE)
    bias = f32(GOVEE_H5112_TEMP_BIAS_C)
    probe1_c = f32(f32(probe1_field / scale) - bias)
    probe2_c = f32(f32(probe2_field / scale) - bias)
    humidity = f32(humid_field / scale)

    # Humidity above 100% RH is physically impossible for this sensor (rejects H5310 status replies).
    if humidity > 100.0:
        return DECODE_FAIL_SANITY

    # History buffer: 10 x 4-byte records, oldest first, each a packed sensor word.
    hist_t1 = [0.0] * GOVEE_H5112_HISTORY_COUNT
    hist_t2 = [0.0] * GOVEE_H5112_HISTORY_COUNT
    hist_hum = [0.0] * GOVEE_H5112_HISTORY_COUNT
    has_history = (msg_class == GOVEE_H5112_MSG_PERIODIC
                   and enc_len >= GOVEE_H5112_HISTORY_OFFSET + GOVEE_H5112_HISTORY_COUNT * 4)
    if has_history:
        for i in range(GOVEE_H5112_HISTORY_COUNT):
            base = GOVEE_H5112_HISTORY_OFFSET + i * 4
            hist_packed = dec[base] | (dec[base + 1] << 8) | (dec[base + 2] << 16) | (dec[base + 3] << 24)
            hist_probe2_field = hist_packed & GOVEE_H5112_PROBE2_MASK
            hist_probe1_field = (hist_packed >> GOVEE_H5112_PROBE1_SHIFT) & GOVEE_H5112_PROBE1_MASK
            hist_humid_field = (hist_packed >> GOVEE_H5112_HUMID_SHIFT) & GOVEE_H5112_HUMID_MASK
            hist_t1[i] = hist_probe1_field / GOVEE_H5112_FIELD_SCALE - GOVEE_H5112_TEMP_BIAS_C
            hist_t2[i] = hist_probe2_field / GOVEE_H5112_FIELD_SCALE - GOVEE_H5112_TEMP_BIAS_C
            hist_hum[i] = hist_humid_field / GOVEE_H5112_FIELD_SCALE

    data = data_make(
        "model", "", DATA_STRING, "Govee-H5112",
        "id", "", DATA_STRING, id_str,
        "id_wire", "", DATA_STRING, id_wire_str,
        "battery_ok", "Battery", DATA_INT, int(battery_pct > 0),
        "battery_pct", "Battery", DATA_INT, battery_pct,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, probe1_c,
        "temperature_2_C", "Temperature2", DATA_FORMAT, "%.1f C", DATA_DOUBLE, probe2_c,
        "humidity", "Humidity", DATA_FORMAT, "%.1f %%", DATA_DOUBLE, humidity)
    if has_history:
        data = data_ary(data, "temperature_C_history", "Temperature history", None,
                        data_array(DATA_DOUBLE, hist_t1))
        data = data_ary(data, "temperature_2_C_history", "Temperature2 history", None,
                        data_array(DATA_DOUBLE, hist_t2))
        data = data_ary(data, "humidity_history", "Humidity history", None, data_array(DATA_DOUBLE, hist_hum))
    data = data_str(data, "mic", "Integrity", None, "CRC")

    decoder.output_data(data)
    return 1
