"""Nidec - Car Remote (313 MHz).

Ported from rtl_433 src/devices/nidec_car_remote.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

Supported model: OUCG8D-344H-A (OEM for Honda). Rolling code, bytes are inverted. The decoder matches on the last 64
bits of the preamble (0xfffffff0), then: SSSS IIIIII 5b CCCC (sequence, 24 bit remote ID, constant 0x5 nibble, button
code, 16 bit security field that is usually truncated: ``security_bits`` tells how many bits were really captured).
"""
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY,
                         FSK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_BUTTONS = {0x3: "Lock", 0x4: "Unlock", 0x5: "Trunk/Panic Short Press", 0x6: "Panic Long Press",
            0xf: "Trunk Long Press"}


@device(key="nidec_car_remote", name="Nidec Car Remote (-f 313.8M -s 1024k)", modulation=FSK_PULSE_PWM,
        short_width=250, long_width=500, reset_limit=1000,
        fields=["model", "id", "security", "security_bits", "sequence", "button_code", "button_str"],
        disabled=1)  # security field is almost always truncated by the demod and isn't a verifiable checksum
def nidec_car_remote_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] < 128:
        return DECODE_ABORT_LENGTH

    pattern = bytes([0xff, 0xff, 0xff, 0xf0, 0, 0, 0, 0])
    offset = bitbuffer.search(0, 0, pattern, 32) + 32

    if bitbuffer.bits_per_row[0] - offset < 56:
        return DECODE_ABORT_EARLY
    # bits actually captured for the trailing 16 bit security field, the rest is extract_bytes() zero-padding
    security_bits = bitbuffer.bits_per_row[0] - offset - 48
    if security_bits > 16:
        security_bits = 16

    bitbuffer.invert()

    bytes_ = bytearray(8)
    bitbuffer.extract_bytes(0, offset, bytes_, 64)

    sequence = (bytes_[0] << 8) | bytes_[1]
    id_ = (bytes_[2] << 16) | (bytes_[3] << 8) | bytes_[4]
    button = bytes_[5] & 0xf
    security = (bytes_[6] << 8) | bytes_[7]

    # upper nibble of byte 5 is constant 0x5 across every real remote/button seen so far
    if (bytes_[5] & 0xf0) != 0x50:
        return DECODE_FAIL_SANITY

    if id_ == 0 or sequence == 0 or id_ == 0xffffff or sequence == 0xffff or security == 0 or security == 0xffff:
        return DECODE_FAIL_SANITY

    # only these 5 button codes have ever been observed on real remotes
    if button not in (0x3, 0x4, 0x5, 0x6, 0xf):
        return DECODE_FAIL_SANITY

    id_str = "%06X" % id_
    security_str = "%04X" % security
    button_str = _BUTTONS.get(button, "?")

    decoder.output_data(data_make(
        "model", "model", DATA_STRING, "Nidec-OUCG8D",
        "id", "ID", DATA_STRING, id_str,
        "security", "", DATA_STRING, security_str,
        "security_bits", "Security Bits", DATA_INT, security_bits,
        "sequence", "Sequence", DATA_INT, sequence,
        "button_code", "Button Code", DATA_INT, button,
        "button_str", "Button", DATA_STRING, button_str))
    return 1
