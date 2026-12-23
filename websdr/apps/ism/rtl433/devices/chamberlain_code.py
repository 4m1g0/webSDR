"""Chamberlain / LiftMaster DIP switch (fixed code) garage door remotes, 7, 8 or 9 switches (disabled by default).

Ported from rtl_433 src/devices/chamberlain_code.c (GPL-2.0-or-later), Copyright (C) 2026 Cristi Libotean <eblis102@gmail.com>.

PCM coded with 1 ms slots, each bit is a symbol of 4 slots: 0 = 0111, 1 = 0011, stop = 0001; a message starts after
a 36 ms gap. Protocol from the Flipper Zero firmware.
"""
from ..bitbuffer import bitrow_get_bit
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_SANITY, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device

CHAMB_SYM_0 = 0x7
CHAMB_SYM_1 = 0x3
CHAMB_SYM_STOP = 0x1


@device(key="chamberlain_code", name="Chamberlain / LiftMaster DIP switch remotes", modulation=OOK_PULSE_PCM,
        short_width=1000, long_width=1000, reset_limit=5000, disabled=1, fields=["model", "bits", "id", "dip"])
def chamberlain_code_decode(decoder, bitbuffer):
    ret = DECODE_ABORT_LENGTH

    for row in range(bitbuffer.num_rows):
        # Up to the last high slot, the gap after it is added as 0 slots
        length = bitbuffer.bits_per_row[row]
        while length > 0 and not bitrow_get_bit(bitbuffer.bb[row], length - 1):
            length -= 1

        # high slot of the first stop, then 9 or 10 symbols
        if length != 1 + 36 and length != 1 + 40:
            continue

        bb = bitbuffer.bb[row]
        if not (bb[0] & 0x80):
            ret = DECODE_ABORT_EARLY
            continue

        count = (length - 1) // 4
        sym = [0] * 10
        for i in range(count):
            s = bytearray(1)
            bitbuffer.extract_bytes(row, 1 + 4 * i, s, 4)
            sym[i] = s[0] >> 4

        # Stop positions per length
        if count == 9 and sym[5] == CHAMB_SYM_STOP and sym[8] == CHAMB_SYM_STOP:
            bits = 8
        elif count == 10 and sym[6] == CHAMB_SYM_STOP and sym[7] == CHAMB_SYM_STOP and sym[9] == CHAMB_SYM_STOP:
            bits = 7
        elif count == 10 and sym[9] == CHAMB_SYM_STOP:
            bits = 9
        else:
            ret = DECODE_FAIL_SANITY
            continue

        # Bits in send order, the stops skipped
        code = 0
        nbits = 0
        valid = True
        for i in range(count - 1):
            if (bits == 8 and i == 5) or (bits == 7 and (i == 6 or i == 7)):
                continue
            if sym[i] == CHAMB_SYM_1:
                code = (code << 1) | 1
            elif sym[i] == CHAMB_SYM_0:
                code = code << 1
            else:
                valid = False
                break
            nbits += 1
            # The 8 bit stop takes the place of bit 2: after the first 5 bits (bits 7 to 3)
            # shift in a 0 placeholder for bit 2, the last 2 bits are then bits 1 and 0
            if bits == 8 and nbits == 5:
                code <<= 1

        if not valid:
            ret = DECODE_FAIL_SANITY
            continue

        if bits == 9:
            order = (8, 7, 6, 5, 4, 3, 0, 1, 2)
            dip = "".join("1" if (code >> o) & 1 else "0" for o in order)
        elif bits == 8:
            order = (7, 6, 5, 4, 3, -1, 0, 1)
            dip = "".join("x" if o < 0 else ("1" if (code >> o) & 1 else "0") for o in order)
        else:
            dip = "".join("1" if (code >> (6 - i)) & 1 else "0" for i in range(7))

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Chamberlain-Code",
            "bits", "Bits", DATA_INT, bits,
            "id", "", DATA_FORMAT, "%03x", DATA_INT, code,
            "dip", "Dip switches", DATA_STRING, dip))
        return 1
    return ret
