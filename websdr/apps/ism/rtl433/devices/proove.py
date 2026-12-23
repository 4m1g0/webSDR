"""Proove / Nexa / KlikAanKlikUit wireless switch decoder.

Ported from rtl_433 src/devices/proove.c (GPL-2.0-or-later), Copyright (C) 2016 Ask Jakobsen, Christian Juncker
Brædstrup.

Packet (32 bits, or 36 with dimmer value): 26 bit transmitter id, group bit, on/off bit, 2 inverted channel bits, 2
inverted unit bits. Every bit is sent as two physical bits (not Manchester, actually ternary), sync + 64 bits.
"""
from ..bitbuffer import BitBuffer
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="proove", name="Proove / Nexa / KlikAanKlikUit Wireless Switch", modulation=OOK_PULSE_PPM, short_width=270,
        long_width=1300, sync_width=2650, tolerance=200, gap_limit=1500, reset_limit=2800,
        fields=["model", "id", "channel", "state", "unit", "group"])
def proove_callback(decoder, bitbuffer):
    # Reject missing sync
    if bitbuffer.syncs_before_row[0] != 1:
        return DECODE_ABORT_EARLY

    # Reject codes of wrong length
    if bitbuffer.bits_per_row[0] != 64:
        return DECODE_ABORT_LENGTH

    databits = BitBuffer()
    # note: not manchester encoded but actually ternary
    bitbuffer.manchester_decode(0, 0, databits, 80)

    # Reject codes when Manchester decoding fails; 32 bits or 36 bits with dimmer value
    if databits.bits_per_row[0] < 32:
        return DECODE_ABORT_LENGTH

    databits.invert()

    b = databits.bb[0]

    id_ = (b[0] << 18) | (b[1] << 10) | (b[2] << 2) | (b[3] >> 6)  # ID 26 bits
    group_cmd = (b[3] >> 5) & 1
    on_bit = (b[3] >> 4) & 1
    channel = ((b[3] >> 2) & 0x03) ^ 0x03  # inverted
    unit = (b[3] & 0x03) ^ 0x03  # inverted

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Proove-Security",
        "id", "House Code", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "state", "State", DATA_STRING, "ON" if on_bit else "OFF",
        "unit", "Unit", DATA_INT, unit,
        "group", "Group", DATA_INT, group_cmd))
    return 1
