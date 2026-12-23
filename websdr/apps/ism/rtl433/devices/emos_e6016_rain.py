"""EMOS E6016 rain gauge.

Ported from rtl_433 src/devices/emos_e6016_rain.c (GPL-2.0-or-later), Copyright (C) 2022 Dirk Utke-Woehlke,
Copyright (C) 2022 Stefan Tomko.

OOK PWM, inverted. Data layout: PP PP PP II BU UU UR RR XX (preamble, id, battery, unknown, rain, checksum).
Raw data: {73} 55 5a 75 cb 13 cf ff ff d6 0
"""
from ..bit_util import add_bytes, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="emos_e6016_rain", name="EMOS E6016 rain gauge", modulation=OOK_PULSE_PWM, short_width=300,
        long_width=800, gap_limit=1000, reset_limit=2500,
        fields=["model", "id", "channel", "battery_ok", "rain_mm", "mic"])
def emos_e6016_rain_decode(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(3, 72)
    if r < 0:
        decoder.log(2, "emos_e6016_rain_decode", "Repeated row fail")
        return DECODE_ABORT_EARLY
    decoder.logf(2, "emos_e6016_rain_decode", "Found row: %d", r)

    b = bitbuffer.bb[r]

    # we expect 73 bits
    if bitbuffer.bits_per_row[r] < 72 or bitbuffer.bits_per_row[r] > 73:
        decoder.log(2, "emos_e6016_rain_decode", "Length check fail")
        return DECODE_ABORT_LENGTH

    # model check 55 5a 75
    if b[0] != 0x55 or b[1] != 0x5a or b[2] != 0x75:
        decoder.log(2, "emos_e6016_rain_decode", "Model check fail")
        return DECODE_ABORT_EARLY

    bitbuffer.invert()

    # verify checksum
    if (add_bytes(b, 8) & 0xff) != b[8]:
        decoder.log(2, "emos_e6016_rain_decode", "Checksum fail")
        return DECODE_FAIL_MIC

    id_ = b[3]
    battery = b[4] >> 6
    rain_raw = (b[6] & 0x0f) << 8 | b[7]
    rain_mm = f32(rain_raw * f32(0.7))

    data = data_make(
        "model", "", DATA_STRING, "EMOS-E6016R",
        "id", "House Code", DATA_INT, id_,
        "battery_ok", "Battery_OK", DATA_INT, int(bool(battery)),
        "rain_mm", "Rain_mm", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
        "mic", "Integrity", DATA_STRING, "CHECKSUM",
        None)
    decoder.output_data(data)
    return 1
