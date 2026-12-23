"""GangQi alarm system remotes.

Ported from rtl_433 src/devices/gangqi.c (GPL-2.0-or-later), Copyright (C) 2026 Cristi Libotean <eblis102@gmail.com>.

433.92 MHz, PWM coded; a message is 34 bits (``SSSS C B XX 2``: 16 bit serial, constant nibble 0xd, button nibble,
8 bit checksum, 2 zero bits) repeated after a 2.2 ms gap. Protocol from the Flipper Zero firmware.
"""
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="gangqi", name="GangQi alarm system remotes", modulation=OOK_PULSE_PWM, short_width=500, long_width=1200,
        gap_limit=2000, reset_limit=5000, tolerance=300, fields=["model", "id", "button", "mic"])
def gangqi_decode(decoder, bitbuffer):
    bitbuffer.invert()

    ret = DECODE_ABORT_LENGTH
    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] != 34:
            continue
        b = bitbuffer.bb[row]

        # Constant nibble and trailing zero bits
        if (b[2] >> 4) != 0xd or (b[4] & 0xc0):
            ret = DECODE_FAIL_SANITY
            continue

        # Validate checksum
        # 0xc8 minus the bytes (the remotes) or 0x02 plus the bytes (also accepted by the receivers)
        sum_ = b[3]
        add = (b[0] + b[1] + b[2]) & 0xFF
        if sum_ != ((0xc8 - add) & 0xFF) and sum_ != ((0x02 + add) & 0xFF):
            ret = DECODE_FAIL_MIC
            continue

        id_ = (b[0] << 8) | b[1]
        button = b[2] & 0x0f

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "GangQi-Remote",
            "id", "", DATA_FORMAT, "%04x", DATA_INT, id_,
            "button", "Button", DATA_FORMAT, "%x", DATA_INT, button,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    return ret
