"""RFXMeter / RFXPower decoder.

Ported from rtl_433 src/devices/rfxmeter.c (GPL-2.0-or-later), Copyright (C) 2022 Christian W. Zuckschwerdt
<zany@triq.net>.

X10RF-like frame, PPM: 48 bit message = 2 bytes address (byte 1 is byte 0 with complemented nibbles), 24 bit counter
value, 4 bit packet type, 4 bit nibble-sum checksum (complemented to 0xf).
"""
from ..bit_util import add_nibbles
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="rfxmeter", name="RfxMeter, RFXPwr", modulation=OOK_PULSE_PPM, short_width=500, long_width=1500,
        gap_limit=2500, reset_limit=5000, fields=["model", "id", "msg_type", "msg_value", "mic"])
def rfxmeter_decode(decoder, bitbuffer):
    fn = "rfxmeter_decode"
    # All RfxMeter packets have one row, but a sync might be decoded as a leading short row.
    if bitbuffer.num_rows != 1 and bitbuffer.num_rows != 2:
        decoder.logf(2, fn, "Too many rows (%u)", bitbuffer.num_rows)
        return DECODE_ABORT_LENGTH

    # All RfxMeter packets have 48 bits.
    b = bitbuffer.bb[bitbuffer.num_rows - 1]
    if bitbuffer.bits_per_row[bitbuffer.num_rows - 1] != 48:
        decoder.logf(2, fn, "Expected 48 bits, got %u bits", bitbuffer.bits_per_row[bitbuffer.num_rows - 1])
        return DECODE_ABORT_LENGTH

    # Check address complement
    if (b[0] ^ 0xf0) != b[1]:
        decoder.log_bitrow(1, fn, b, 48, "Address error")
        return DECODE_FAIL_SANITY

    # Check message checksum, a nibble sum over the whole message complemented to 0xf
    chk = add_nibbles(b, 6)
    if (chk & 0x0f) != 0x0f:
        decoder.log_bitrow(1, fn, b, 48, "Checksum error")
        return DECODE_FAIL_MIC

    address = b[0]
    msg_value = (b[4] << 16) | (b[2] << 8) | b[3]
    msg_type = b[5] >> 4

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "RfxMeter",
        "id", "Id", DATA_INT, address,
        "msg_type", "Msg Type", DATA_INT, msg_type,
        "msg_value", "Msg Value", DATA_INT, msg_value,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
