"""Siemens 5WY72XX - Car Remote (315 MHz).

Ported from rtl_433 src/devices/siemens_5wy72xx.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

FCC ID M3N5WY72XX (OEM for DaimlerChrysler SKREEK CS and RS platforms). Rolling code with unencrypted sequence number,
little endian: PPPP IIIIIIII bbbbbbbb SSSS EEEEEEEE CC (16 bit preamble, 32 bit id, 8 bit button, 16 bit sequence, 32 bit
encrypted, 8 bit XOR of the whole payload except the preamble).
"""
from ..bit_util import add_bytes, xor_bytes
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device

BUTTON_STRINGS = ("Lock",  # 0x01
                  "Unlock",  # 0x02
                  "Trunk",  # 0x04
                  "Panic",  # 0x0f
                  "Left Door",  # 0x10
                  "Right Door")  # 0x20


@device(key="siemens_5wy72xx_car_remote", name="Siemens 5WY72XX Car Remote (-f 315.1M)",
        modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=220, reset_limit=10000,
        fields=["model", "id", "encrypted", "button_code", "button_str", "sequence", "mic"])
def siemens_5wy72xx_car_remote_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] < 113 or bitbuffer.num_rows > 1:
        return DECODE_ABORT_LENGTH

    pattern = bytes([0x60, 0x01])
    offset = bitbuffer.search(0, 0, pattern, 16) + 16

    bytes_ = bytearray(12)
    bitbuffer.extract_bytes(0, offset, bytes_, 96)

    sum_ = add_bytes(bytes_, 12)
    if sum_ == 0 or sum_ == 0xff * 12:
        return DECODE_FAIL_SANITY

    if xor_bytes(bytes_, 12) != 0:
        return DECODE_FAIL_MIC

    # parse payload
    id_str = "%02X%02X%02X%02X" % (bytes_[3], bytes_[2], bytes_[1], bytes_[0])
    button = bytes_[4]
    sequence = (bytes_[5] << 8) | bytes_[6]
    encrypted_str = "%02X%02X%02X%02X" % (bytes_[10], bytes_[9], bytes_[8], bytes_[7])

    # parse buttons
    button_str = "; ".join(BUTTON_STRINGS[i] for i in range(6) if button & (1 << i))

    decoder.output_data(data_make(
        "model", "model", DATA_STRING, "Siemens-5WY72XX",
        "id", "ID", DATA_STRING, id_str,
        "encrypted", "", DATA_STRING, encrypted_str,
        "button_code", "Button Code", DATA_INT, button,
        "button_str", "Button", DATA_STRING, button_str,
        "sequence", "Sequence", DATA_INT, sequence,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
