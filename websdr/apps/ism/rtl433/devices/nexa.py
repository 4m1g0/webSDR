"""Nexa decoder.

Ported from rtl_433 src/devices/nexa.c (GPL-2.0-or-later), Copyright (C) 2017 Christian Juncker Brædstrup.

Might be similar to an x1527. Tested with the magnetic sensor LMST-606; packet gap is 10 ms.
"""
from ..bit_util import u32
from ..bitbuffer import BitBuffer
from ..constants import DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, OOK_PULSE_PPM
from ..output import data_make
from ..registry import device


@device(key="nexa", name="Nexa", modulation=OOK_PULSE_PPM, short_width=270,  # 1:1
        long_width=1300,  # 1:5
        sync_width=2650,  # 1:10, tuned to widely match 2450 to 2850
        tolerance=200, gap_limit=1500, reset_limit=2800,
        fields=["model", "id", "channel", "state", "unit", "group"])
def nexa_callback(decoder, bitbuffer):
    # Reject missing sync
    if bitbuffer.syncs_before_row[0] != 1:
        return DECODE_ABORT_EARLY

    # Reject codes of wrong length
    if bitbuffer.bits_per_row[0] != 64 and bitbuffer.bits_per_row[0] != 72:
        return DECODE_ABORT_LENGTH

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
    channel = ((b[3] >> 2) & 0x03) ^ 0x03  # inverted
    unit = (b[3] & 0x03) ^ 0x03  # inverted

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Nexa-Security",
        "id", "House Code", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "state", "State", DATA_STRING, "ON" if on_bit else "OFF",
        "unit", "Unit", DATA_INT, unit,
        "group", "Group", DATA_INT, group_cmd))
    return 1
