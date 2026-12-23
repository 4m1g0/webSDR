"""Maverick XR-50 BBQ Sensor Europe Version.

Ported from rtl_433 src/devices/maverick_xr50.c (GPL-2.0-or-later), Copyright (C) 2025 Luca Pinasco.

FSK PCM. After the sync word: 16 bit ID, 4 probes of {4 bit flags, 12 bit temperature, 12 bit high setpoint, 12 bit
low setpoint} (offset 500, scale 10) and a CRC-8 (poly 0x31, init 0x00) over the previous 22 bytes.
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

_FIELDS = ["model", "id"]
for _i in range(1, 5):
    _FIELDS += ["probe_%d_flags" % _i, "temperature_%d_C" % _i, "setpoint_high_%d_C" % _i, "setpoint_low_%d_C" % _i]
_FIELDS.append("mic")


def _celsius(raw):
    return f32((raw - 500) * f32(0.1))


@device(key="maverick_xr50", name="Maverick XR-50 BBQ Sensor", modulation=FSK_PULSE_PCM, short_width=107,
        long_width=107, reset_limit=2200, fields=_FIELDS)
def maverick_xr50_decode(decoder, bitbuffer):
    preamble = bytes([0xd2, 0xaa, 0x2d, 0xd4])

    b = bytearray(23)

    if bitbuffer.num_rows > 1:
        decoder.logf(1, "maverick_xr50_decode", "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_FAIL_SANITY

    msg_len = bitbuffer.bits_per_row[0]
    start_pos = bitbuffer.search(0, 0, preamble, len(preamble) * 8)

    if start_pos >= msg_len:
        decoder.log(3, "maverick_xr50_decode", "Sync word not found")
        return DECODE_ABORT_LENGTH

    if (msg_len - start_pos) < 184:
        decoder.logf(1, "maverick_xr50_decode", "Packet too short: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    start_pos += len(preamble) * 8

    # Need 23 bytes, last bit are useless trailing bits
    bitbuffer.extract_bytes(0, start_pos, b, 23 * 8)

    if crc8(b, 23, 0x31, 0x00):
        decoder.logf(1, "maverick_xr50_decode", "CRC Error, found: %02x, expected: %02x", b[22],
                     crc8(b, 22, 0x31, 0x00))
        return DECODE_FAIL_MIC

    decoder.log_bitrow(1, "maverick_xr50_decode", b, 23 * 8, "MSG")

    id_ = (b[0] << 8) | b[1]

    # (flags, temp_raw, high_raw, low_raw) of the 4 probes at byte offsets 2, 7, 12, 17
    probes = []
    for o in (2, 7, 12, 17):
        flags = (b[o] & 0xf0) >> 4
        temp_raw = ((b[o] & 0x0f) << 8) | b[o + 1]
        high_raw = (b[o + 2] << 4) | ((b[o + 3] & 0xf0) >> 4)
        low_raw = ((b[o + 3] & 0x0f) << 8) | b[o + 4]
        probes.append((flags, temp_raw, high_raw, low_raw))

    args = ["model", "", DATA_STRING, "Maverick-XR50",
            "id", "", DATA_FORMAT, "%04x", DATA_INT, id_]
    for n, (flags, temp_raw, high_raw, low_raw) in enumerate(probes, 1):
        args += ["probe_%d_flags" % n, "Flags Probe %d" % n, DATA_FORMAT, "%1x", DATA_INT, flags,
                 "temperature_%d_C" % n, "Temperature %d" % n, DATA_COND, temp_raw != 0, DATA_FORMAT, "%.1f C",
                 DATA_DOUBLE, _celsius(temp_raw),
                 "setpoint_high_%d_C" % n, "Setpoint %d high" % n, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
                 _celsius(high_raw),
                 "setpoint_low_%d_C" % n, "Setpoint %d low" % n, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
                 _celsius(low_raw)]
    args += ["mic", "Integrity", DATA_STRING, "CRC"]
    decoder.output_data(data_make(*args))
    return 1
