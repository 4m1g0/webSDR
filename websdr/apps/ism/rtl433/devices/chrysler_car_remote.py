"""Chrysler - Car Remote (315 MHz).

Ported from rtl_433 src/devices/chrysler_car_remote.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

Fixed code message, bytes inverted and reflected: IIIIIIII bbbb x d xx CC (32 bit id, 4 bit button, multi-press flag,
8 bit checksum).
"""
from ..bit_util import add_bytes, reflect_bytes
from ..constants import DATA_INT, DATA_STRING, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="chrysler_car_remote", name="Chrysler Car Remote (-f 315.1M -s 920k)", modulation=OOK_PULSE_PWM,
        short_width=350, long_width=350 * 2, reset_limit=350 * 50, sync_width=350 * 21, gap_limit=350 * 12,
        tolerance=100, fields=["model", "id", "button_code", "button_str", "mic"])
def chrysler_car_remote_decode(decoder, bitbuffer):
    events = 0

    bitbuffer.invert()

    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] >= 49:
            offset = 49  # try 49 bits from the end
        elif bitbuffer.bits_per_row[row] == 48:
            offset = 48  # try 48 bits from the end
        else:
            continue  # return DECODE_ABORT_LENGTH;

        bytes_ = bytearray(6)
        bitbuffer.extract_bytes(row, bitbuffer.bits_per_row[row] - offset, bytes_, 48)
        reflect_bytes(bytes_, 6)

        sum_ = add_bytes(bytes_, 5)
        if (sum_ & 0xff) != bytes_[5]:
            continue  # return DECODE_FAIL_MIC;

        if sum_ == 0 or sum_ == 0xff * 5:
            continue  # return DECODE_FAIL_SANITY;

        # parse id
        id_ = (bytes_[0] << 24) | (bytes_[1] << 16) | (bytes_[2] << 8) | bytes_[3]
        id_str = "%08X" % id_

        # parse button
        button = bytes_[4] >> 4
        multi_press = (bytes_[4] & 0x4) != 0
        button_strings = ("Unlock", "Lock", "Panic")
        names = []
        mask = 0x01
        for i in range(3):
            if button & mask:
                names.append(button_strings[i])
            mask <<= 1
        matches = len(names)
        button_str = "; ".join(names)

        if not matches or (matches > 1 and not multi_press) or (matches == 1 and multi_press):
            continue  # return DECODE_FAIL_SANITY;

        decoder.output_data(data_make(
            "model", "model", DATA_STRING, "Chrysler-CarRemote",
            "id", "ID", DATA_STRING, id_str,
            "button_code", "Button Code", DATA_INT, button,
            "button_str", "Button", DATA_STRING, button_str,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        events += 1
    return events
