"""FT-004-B Temperature Sensor.

Ported from rtl_433 src/devices/ft004b.c (GPL-2.0-or-later), Copyright (C) 2017 George Hopkins <george-hopkins@null.net>.

The sensor sends a packet every 60 seconds. Each frame of 46 bits is sent 3 times without padding/pauses.

    Format: FFFFFFFF ???????? ???????? tttttttt TTT????? ??????
       Fixed type code: 0xf4, Temperature (t=lsb, T=msb), Unknown (?)

    {137} 2f cf 24 78 21 c8 bf 3c 91 e0 87 22 fc f2 47 82 1c 80
"""
from ..bit_util import f32, reverse8
from ..bitbuffer import bitrow_get_byte
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY,
                         OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="ft004b", name="FT-004-B Temperature Sensor", modulation=OOK_PULSE_PPM, short_width=1956,
        long_width=3900, gap_limit=4000, reset_limit=4000, fields=["model", "temperature_C"])
def ft004b_callback(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] != 137 and bitbuffer.bits_per_row[0] != 138:
        return DECODE_ABORT_LENGTH

    # take the majority of all 46 bits (pattern is sent 3 times) and reverse them
    msg = bitbuffer.bb[0]
    for i in range((46 + 7) // 8):
        a = bitrow_get_byte(msg, i * 8)
        b = bitrow_get_byte(msg, i * 8 + 46)
        c = bitrow_get_byte(msg, i * 8 + 46 * 2)
        msg[i] = reverse8((a & b) | (b & c) | (a & c))

    if msg[0] != 0xf4:
        return DECODE_FAIL_SANITY

    temp_raw = ((msg[4] & 0x7) << 8) | msg[3]
    temperature = f32(f32(temp_raw * f32(0.05)) - f32(40.0))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "FT-004B",
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature))
    return 1
