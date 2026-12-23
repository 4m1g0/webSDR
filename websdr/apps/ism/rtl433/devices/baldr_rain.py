"""Baldr / RainPoint Rain Gauge protocol.

Ported from rtl_433 src/devices/baldr_rain.c (GPL-2.0-or-later), Copyright (C) 2023 Christian W. Zuckschwerdt.

The sensor sends 36 bits 13 times (PPM, ~500 us pulse, ~1000 us / ~2000 us gaps, ~4000 us sync gap). Nibbles
``II IF RR RR R``: 8 or 12 bit ID, 4 bit flags, 20 bit rain in inch/1000. No validity check, no checksum.
"""
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="baldr_rain", name="Baldr / RainPoint rain gauge.", modulation=OOK_PULSE_PPM, short_width=1000,
        long_width=2000, gap_limit=3000, reset_limit=5000,
        priority=10,  # Eliminate false positives by letting Rubicson-Temperature go earlier
        disabled=1,  # no validity, no checksum
        fields=["model", "id", "flags", "rain_in"])
def baldr_rain_decode(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(3, 36)
    if r < 0:
        return DECODE_ABORT_EARLY
    b = bitbuffer.bb[r]

    # we expect 36 bits but there might be a trailing 0 bit
    if bitbuffer.bits_per_row[r] > 37:
        return DECODE_ABORT_LENGTH

    # Reduce false positives.
    if (b[0] == 0 and b[2] == 0 and b[3] == 0) or (b[0] == 0xff and b[2] == 0xff and b[3] == 0xff):
        return DECODE_ABORT_EARLY

    id_ = (b[0] << 4) | (b[1] >> 4)
    flags = b[1] & 0x0f
    rain_in = (b[2] << 12) | (b[3] << 4) | (b[4] >> 4)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Baldr-Rain",
        "id", "", DATA_FORMAT, "%03x", DATA_INT, id_,
        "flags", "Flags", DATA_FORMAT, "%x", DATA_INT, flags,
        "rain_in", "Rain", DATA_FORMAT, "%.3f in", DATA_DOUBLE, rain_in * 0.001))
    return 1
