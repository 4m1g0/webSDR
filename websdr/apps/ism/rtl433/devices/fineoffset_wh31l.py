"""Ambient Weather (Fine Offset) WH31L lightning-strike sensor, also FineOffset WH57.

Ported from rtl_433 src/devices/fineoffset_wh31l.c (GPL-2.0-or-later), Copyright (C) 2021 Christian W. Zuckschwerdt
<zany@triq.net>, based on protocol analysis by @MksRasp.

915 MHz FSK PCM, 56 us bit length, preamble 0xaaaaaaaaaa and 0x2dd4 sync word. Data layout:

    YY SI II II FF KK CC XX AA ?? ?
"""
from ..bit_util import add_bytes, crc8, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="fineoffset_wh31l", name="Ambient Weather WH31L (FineOffset WH57) Lightning-Strike sensor",
        modulation=FSK_PULSE_PCM, short_width=56, long_width=56, reset_limit=1000,
        fields=["model", "id", "battery_ok", "state", "flags", "storm_dist_km", "strike_count", "mic"])
def fineoffset_wh31l_decode(decoder, bitbuffer):
    fn = "fineoffset_wh31l_decode"
    preamble = bytes([0xaa, 0x2d, 0xd4])  # (partial) preamble and sync word

    row = 0
    # Search for preamble and sync-word
    start_pos = bitbuffer.search(row, 0, preamble, 24)
    # No preamble detected
    if start_pos == bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_EARLY
    decoder.logf(1, fn, "WH31L detected, buffer is %d bits length", bitbuffer.bits_per_row[row])

    # Remove preamble and sync word, keep whole payload
    b = bytearray(9)
    bitbuffer.extract_bytes(row, start_pos + 24, b, 9 * 8)

    # Check type code
    if b[0] != 0x57:
        return DECODE_ABORT_EARLY

    # Validate checksums
    c_crc = crc8(b, 8, 0x31, 0x00)
    if c_crc:
        decoder.log(1, fn, "bad CRC")
        return DECODE_FAIL_MIC
    c_sum = (add_bytes(b, 8) - b[8]) & 0xFF
    if c_sum:
        decoder.log(1, fn, "bad SUM")
        return DECODE_FAIL_MIC

    state = b[1] >> 4
    id_ = ((b[1] & 0xf) << 16) | (b[2] << 8) | b[3]
    flags = (state << 12) | (b[4] << 4) | (b[5] >> 4)
    battery_ok = (b[4] & 0x06) >> 1  # 0 to 2
    s_dist = b[5] & 0x3f
    s_count = b[6]

    if state == 0:
        state_str = "reset"
    elif state == 1:
        state_str = "interference"
    elif state == 4:
        state_str = "noise"
    elif state == 8:
        state_str = "strike"
    else:
        state_str = "unknown"

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "FineOffset-WH31L",
        "id", "", DATA_INT, id_,
        "battery_ok", "Battery level", DATA_DOUBLE, f32(battery_ok * f32(0.5)),
        "state", "State", DATA_STRING, state_str,
        "flags", "Flags", DATA_FORMAT, "%04x", DATA_INT, flags,
        "storm_dist_km", "Storm Distance", DATA_COND, s_dist != 63, DATA_FORMAT, "%d km", DATA_INT, s_dist,
        "strike_count", "Strike Count", DATA_INT, s_count,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
