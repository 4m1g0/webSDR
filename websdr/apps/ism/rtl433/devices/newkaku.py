"""Kaku decoder (KlikAanKlikUit).

Ported from rtl_433 src/devices/newkaku.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Might be similar to an x1527. Two bits map to 2 states (0 1 -> 0, 1 0 -> 1, 1 1 -> DIM with 4 extra bits).
26 bit address, group bit, status bit, 4 bit unit, [4 bit dim level].
"""
from ..bit_util import u32
from ..bitbuffer import BitBuffer
from ..constants import DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, OOK_PULSE_PPM
from ..output import data_make
from ..registry import device


@device(key="newkaku", name="KlikAanKlikUit Wireless Switch", modulation=OOK_PULSE_PPM, short_width=300,  # 1:1
        long_width=1400,  # 1:5
        sync_width=2650,  # 1:10, tuned to widely match 2450 to 2850
        tolerance=200, reset_limit=3200,
        fields=["model", "id", "unit", "group_call", "command", "dim", "dim_value"])
def newkaku_callback(decoder, bitbuffer):
    b = bitbuffer.bb[0]

    # Reject missing sync
    if bitbuffer.syncs_before_row[0] != 1:
        return DECODE_ABORT_EARLY

    # Reject codes of wrong length
    if bitbuffer.bits_per_row[0] != 64 and bitbuffer.bits_per_row[0] != 72:
        return DECODE_ABORT_LENGTH

    # 11 for command indicates DIM, 4 extra bits indicate DIM value
    dim_cmd = (b[6] & 0x03) == 0x03
    if dim_cmd:
        b[6] &= 0xfe  # change DIM to ON to use Manchester

    databits = BitBuffer()
    # note: not manchester encoded but actually ternary
    pos = bitbuffer.manchester_decode(0, 0, databits, 80)
    databits.invert()

    # Reject codes when Manchester decoding fails
    if pos != 64 and pos != 72:
        return DECODE_ABORT_LENGTH

    b = databits.bb[0]

    id_ = u32((b[0] << 18) | (b[1] << 10) | (b[2] << 2) | (b[3] >> 6))  # ID 26 bits
    group_cmd = (b[3] >> 5) & 1
    on_bit = (b[3] >> 4) & 1
    unit = b[3] & 0x0f
    dv = b[4] >> 4

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "KlikAanKlikUit-Switch",
        "id", "", DATA_INT, id_,
        "unit", "Unit", DATA_INT, unit,
        "group_call", "Group Call", DATA_STRING, "Yes" if group_cmd else "No",
        "command", "Command", DATA_STRING, "On" if on_bit else "Off",
        "dim", "Dim", DATA_STRING, "Yes" if dim_cmd else "No",
        "dim_value", "Dim Value", DATA_INT, dv))
    return 1
