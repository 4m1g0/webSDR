"""GM - Car Remote (General Motors ABO1502T, 315 MHz).

Ported from rtl_433 src/devices/gm_car_remote.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

Data layout: PP xxxx cccc IIIIIIII SSSSSS EEEEEE CC (rolling code with unencrypted sequence number).
"""
from ..bit_util import add_bytes, add_nibbles
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device

_BUTTONS = {0x1: "Unlock", 0x2: "Lock", 0x3: "Trunk", 0x4: "Panic"}


@device(key="gm_car_remote", name="GM ABO1502T Car Remote (-f 314.9M)", modulation=OOK_PULSE_PPM, short_width=300,
        long_width=500, reset_limit=20000,
        fields=["model", "id", "encrypted", "button_code", "button_str", "sequence", "mic"])
def gm_car_remote_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] < 113 or bitbuffer.num_rows > 1:
        return DECODE_ABORT_LENGTH

    # a long wake up payload is sent that may be truncated, so start from the end of the payload.
    offset = bitbuffer.bits_per_row[0] - 113

    bytes_ = bytearray(14)
    bitbuffer.extract_bytes(0, offset, bytes_, 112)

    # check one byte from the wake up signal
    if bytes_[0] != 0xff:
        return DECODE_FAIL_SANITY

    # validate mic
    button_checksum = add_nibbles(bytes_[2:], 1)
    if button_checksum == 0 or (button_checksum & 0xf) != 0:
        return DECODE_FAIL_MIC

    full_checksum = add_bytes(bytes_[1:], 13)
    if full_checksum == 0 or (full_checksum & 0xff) != 0:
        return DECODE_FAIL_MIC

    # parse payload
    button = bytes_[2] & 0x7
    id_ = (bytes_[3] << 24) | (bytes_[4] << 16) | (bytes_[5] << 8) | bytes_[6]
    sequence = (bytes_[7] << 16) | (bytes_[8] << 8) | bytes_[9]
    encrypted = (bytes_[10] << 16) | (bytes_[11] << 8) | bytes_[12]

    id_str = "%02X%08X" % (bytes_[1], id_)
    encrypted_str = "%06X" % encrypted
    button_str = _BUTTONS.get(button, "?")

    decoder.output_data(data_make(
        "model", "model", DATA_STRING, "GM-ABO1502T",
        "id", "ID", DATA_STRING, id_str,
        "encrypted", "", DATA_STRING, encrypted_str,
        "button_code", "Button Code", DATA_INT, button,
        "button_str", "Button", DATA_STRING, button_str,
        "sequence", "Sequence", DATA_INT, sequence,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
