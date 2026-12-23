"""Hollarm alarm system remotes.

Ported from rtl_433 src/devices/hollarm.c (GPL-2.0-or-later), Copyright (C) 2026 Cristi Libotean
<eblis102@gmail.com>.

433.92 MHz, PPM coded with 200 us pulses, 0 = 1000 us gap, 1 = 1600 us gap. 42 bit messages (41 bit rows).
Layout: ``SSSSSS U B XX 00`` (24 bit serial, 4 bit unknown, 4 bit button, 8 bit checksum, 2 zero bits).
"""
from ..bit_util import add_bytes
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="hollarm", name="Hollarm alarm system remotes", modulation=OOK_PULSE_PPM, short_width=1000,
        long_width=1600, gap_limit=2000, reset_limit=5000, tolerance=250, disabled=1,
        fields=["model", "id", "button", "mic"])
def hollarm_decode(decoder, bitbuffer):
    ret = DECODE_ABORT_LENGTH
    for row in range(bitbuffer.num_rows):
        len_ = bitbuffer.bits_per_row[row]
        if len_ != 41 and len_ != 42:
            continue
        b = bitbuffer.bb[row]

        # Trailing 0 bits
        if b[5] & 0x80:
            ret = DECODE_FAIL_SANITY
            continue
        # Validate checksum
        if (add_bytes(b, 4) & 0xff) != b[4]:
            ret = DECODE_FAIL_MIC
            continue
        # Reject all 0 codes
        if not b[0] and not b[1] and not b[2] and not b[3]:
            ret = DECODE_FAIL_SANITY
            continue

        id_ = (b[0] << 16) | (b[1] << 8) | b[2]
        button = b[3] & 0x0f

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Hollarm-Remote",
            "id", "", DATA_FORMAT, "%06x", DATA_INT, id_,
            "button", "Button", DATA_FORMAT, "%x", DATA_INT, button,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1
    return ret
