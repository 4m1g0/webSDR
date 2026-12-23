"""Opus/Imagintronix XT300 Soil Moisture Sensor.

Ported from rtl_433 src/devices/opus_xt300.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

6 byte rows: FF ID SM TT ?? CC (preamble, 0101 01ID, soil moisture %, temperature + 40 C, spare, sum of bytes 1-4).
"""
from ..bit_util import add_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="opus_xt300", name="Opus/Imagintronix XT300 Soil Moisture", modulation=OOK_PULSE_PWM, short_width=544,
        long_width=932, gap_limit=10000, reset_limit=31000,
        fields=["model", "channel", "temperature_C", "moisture", "mic"])
def opus_xt300_decode(decoder, bitbuffer):
    ret = 0
    fail_code = 0

    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] != 48:
            fail_code = DECODE_ABORT_LENGTH
            continue

        b = bitbuffer.bb[row]

        if not b[0] and not b[1] and not b[2] and not b[3]:
            decoder.log(2, "opus_xt300_decode", "DECODE_FAIL_SANITY data all 0x00")
            fail_code = DECODE_FAIL_SANITY
            continue

        if b[0] != 0xFF and ((b[1] | 0x1) & 0xFD) == 0x55:
            fail_code = DECODE_ABORT_EARLY
            continue
        chk = add_bytes(b[1:], 4)  # sum bytes 1-4
        chk = chk & 0xFF
        if chk != 0 and chk != b[5]:
            fail_code = DECODE_FAIL_MIC
            continue

        channel = b[1] & 0x03
        temp = b[3] - 40
        moisture = b[2]

        # unverified sales advert say Outdoor temperature range: -40°C to +65°C
        # test for Boiling water; over 100% soil humidity ?
        if temp > 100 or moisture > 101:
            fail_code = DECODE_FAIL_SANITY
            continue

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Opus-XT300",
            "channel", "Channel", DATA_INT, channel,
            "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temp),
            "moisture", "Moisture", DATA_FORMAT, "%d %%", DATA_INT, moisture,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        ret += 1
    return ret if ret > 0 else fail_code
