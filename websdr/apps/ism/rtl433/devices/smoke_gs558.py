"""Wireless Smoke & Heat Detector GS 558.

Ported from rtl_433 src/devices/smoke_gs558.c (GPL-2.0-or-later), Copyright (C) 2017 Christian W. Zuckschwerdt.
"""
from ..bit_util import f32, reverse8
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY,
                         OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="smoke_gs558", name="Wireless Smoke and Heat Detector GS 558", modulation=OOK_PULSE_PWM,
        short_width=436, long_width=1202, gap_limit=f32(1299 * f32(1.5)), reset_limit=f32(11764 * f32(1.2)),
        disabled=1, fields=["model", "id", "unit", "learn", "code"])  # disabled: false positives with EV1527
def smoke_gs558_callback(decoder, bitbuffer):
    learn = 0

    if bitbuffer.num_rows < 3:
        return DECODE_ABORT_EARLY  # truncated transmission

    bitbuffer.invert()

    for r in range(bitbuffer.num_rows):
        b = bitbuffer.bb[r]

        # count learn pattern and strip
        if bitbuffer.bits_per_row[r] >= 24 and b[0] == 0x55 and b[1] == 0x55 and b[2] == 0x55:
            learn += 1
            bitbuffer.bits_per_row[r] = 0

        # strip end-of-packet pulse
        if bitbuffer.bits_per_row[r] in (26, 27) and b[3] == 0:
            bitbuffer.bits_per_row[r] = 24

    r = bitbuffer.find_repeated_row(3, 24)
    if r < 0:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[r] > 4 * 8:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[r]

    b[0] = reverse8(b[0])
    b[1] = reverse8(b[1])
    b[2] = reverse8(b[2])

    unit = b[0] & 0x1f  # 5 bits
    id_ = ((b[2] & 0x0f) << 11) | (b[1] << 3) | (b[0] >> 5)  # 15 bits

    if id_ == 0 or id_ == 0x7fff:
        return DECODE_FAIL_SANITY  # reject min/max to reduce false positives

    code_str = "%02x%02x%02x" % (b[2], b[1], b[0])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Smoke-GS558",
        "id", "", DATA_INT, id_,
        "unit", "", DATA_INT, unit,
        "learn", "", DATA_INT, int(learn > 1),
        "code", "Raw Code", DATA_STRING, code_str))
    return 1
