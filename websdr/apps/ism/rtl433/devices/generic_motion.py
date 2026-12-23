"""Generic off-brand wireless motion sensor and alarm system on 433.3MHz.

Ported from rtl_433 src/devices/generic_motion.c (GPL-2.0-or-later), Copyright (C) 2015 Christian W. Zuckschwerdt
<zany@triq.net>.

Example codes are: 80042 Arm alarm, 80002 Disarm alarm, 80008 System ping (every 15 minutes), 800a2, 800c2, 800e2
Motion event (following motion detection the sensor will blackout for 90 seconds).
"""
from ..constants import DATA_STRING, DECODE_ABORT_EARLY, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="generic_motion", name="Generic wireless motion sensor", modulation=OOK_PULSE_PWM, short_width=888,
        long_width=(1332 + 1784) / 2, sync_width=1784 + 670, gap_limit=1200, reset_limit=2724 * 1.5,
        fields=["model", "code"])
def generic_motion_callback(decoder, bitbuffer):
    for i in range(bitbuffer.num_rows):
        b = bitbuffer.bb[i]
        # strictly validate package as there is no checksum
        if (bitbuffer.bits_per_row[i] != 20
                or (b[1] == 0 and b[2] == 0)
                or (b[1] == 0xff and b[2] == 0xf0)
                or bitbuffer.count_repeats(i, 0) < 3):
            continue  # DECODE_ABORT_EARLY

        code = (b[0] << 12) | (b[1] << 4) | (b[2] >> 4)
        code_str = "%05x" % code

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Generic-Motion",
            "code", "", DATA_STRING, code_str))
        return 1
    return DECODE_ABORT_EARLY
