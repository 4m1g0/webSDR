"""Power Smart blind remotes.

Ported from rtl_433 src/devices/power_smart.c (GPL-2.0-or-later), Copyright (C) 2026 Cristi Libotean
<eblis102@gmail.com>.

433.92 MHz, Manchester coded with 225 us half bits (1 = high then low). A 64 bit message is sent 8 times without gap:
FD KCCCCCCD DDDDDDDK YY AA ~(KCCCCCCD DDDDDDDK) WW (button, channel, data, inverted copy, check byte Y = ~W - 1).
Protocol from the Flipper Zero firmware power_smart.c.
"""
from ..bitbuffer import BitBuffer
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device

_CONTROL = ["Unknown", "Down", "Up", "Stop"]


@device(key="power_smart", name="Power Smart blind remotes", modulation=OOK_PULSE_PCM, short_width=225,
        long_width=225, reset_limit=1000, fields=["model", "id", "channel", "button", "control", "mic"])
def power_smart_decode(decoder, bitbuffer):
    # 0xfd Manchester coded, 1 = 10
    preamble = bytes([0xaa, 0xa6])

    ret = DECODE_ABORT_EARLY
    for row in range(bitbuffer.num_rows):
        len_ = bitbuffer.bits_per_row[row]
        pos = 0
        while True:
            pos = bitbuffer.search(row, pos, preamble, 16)
            if pos + 128 > len_:
                break
            mc = BitBuffer()
            bitbuffer.manchester_decode(row, pos, mc, 64)
            pos += 2
            if mc.bits_per_row[0] < 64:
                ret = DECODE_ABORT_LENGTH
                continue
            mc.invert()
            b = mc.bb[0]

            if b[0] != 0xfd or b[4] != 0xaa:
                ret = DECODE_FAIL_SANITY
                continue
            # Validate inverted copy and check byte
            if (b[1] ^ b[5]) != 0xff or (b[2] ^ b[6]) != 0xff or b[3] != ((~b[7] - 1) & 0xFF):
                ret = DECODE_FAIL_MIC
                continue

            button = ((b[1] >> 6) & 0x2) | (b[2] & 0x1)
            channel = (b[1] >> 1) & 0x3f
            id_ = ((((b[1] & 0x7f) << 7) | (b[2] >> 1)) << 8) | b[3]

            decoder.output_data(data_make(
                "model", "", DATA_STRING, "PowerSmart-Remote",
                "id", "", DATA_FORMAT, "%06x", DATA_INT, id_,
                "channel", "Channel", DATA_INT, channel,
                "button", "Button", DATA_INT, button,
                "control", "Control", DATA_STRING, _CONTROL[button],
                "mic", "Integrity", DATA_STRING, "CHECKSUM"))
            return 1
    return ret
