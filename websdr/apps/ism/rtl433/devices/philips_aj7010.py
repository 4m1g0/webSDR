"""Philips outdoor temperature sensor (AJ7010).

Ported from rtl_433 src/devices/philips_aj7010.c (GPL-2.0-or-later), Copyright (C) 2018 Nicolas Jourden
<nicolas.jourden@laposte.net>.

Inspired by the Philips AJ3650 driver. 40 bit packets (2000 us short / 6000 us long, preceded by 3 sync pulses):
00000000 0ccccccc tttttttt TTTTTTTT XXXXXXXX (channel 0x5A/0x45/0x36 = 1/2/3, ADC temperature, XOR sum).
"""
from ..bit_util import f32, xor_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="philips_aj7010", name="Philips outdoor temperature sensor (type AJ7010)", modulation=OOK_PULSE_PWM,
        short_width=2000, long_width=6000, sync_width=1000, reset_limit=30000,
        fields=["time", "model", "channel", "temperature_C", "mic"])
def philips_aj7010_decode(decoder, bitbuffer):
    bitbuffer.invert()

    # Correct number of rows?
    if bitbuffer.num_rows != 1:
        decoder.logf(1, "philips_aj7010_decode", "wrong number of rows (%d)", bitbuffer.num_rows)
        return DECODE_ABORT_LENGTH

    # Correct bit length?
    if bitbuffer.bits_per_row[0] != 40:
        if bitbuffer.bits_per_row[0] != 0:
            decoder.logf(1, "philips_aj7010_decode", "wrong number of bits (%d)", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[0]

    # No need to decode/extract values for simple test
    if not b[0] and not b[2] and not b[3] and not b[4]:
        decoder.log(2, "philips_aj7010_decode", "DECODE_FAIL_SANITY data all 0xff")
        return DECODE_FAIL_SANITY

    # Correct start sequence?
    if b[0] != 0x00:
        decoder.log(1, "philips_aj7010_decode", "wrong start nibble")
        return DECODE_FAIL_SANITY

    # Correct checksum?
    if xor_bytes(b, 5) and (xor_bytes(b, 3) ^ b[4]):
        decoder.log(1, "philips_aj7010_decode", "bad checksum")
        return DECODE_FAIL_MIC

    # Channel
    channel = b[1]
    if channel == 0x36:
        channel = 3
    elif channel == 0x45:
        channel = 2
    elif channel == 0x5A:
        channel = 1
    else:
        channel = 0
    decoder.logf(1, "philips_aj7010_decode", "channel decoded is %d", channel)

    # Temperature
    temp_raw = ((b[3] & 0x3f) << 8) | b[2]
    temp_c = f32(f32(temp_raw / f32(353.0)) - f32(9.2))  # TODO: this is very likely wrong
    decoder.logf(1, "philips_aj7010_decode", "temperature: raw: %d %08X converted: %.2f", temp_raw, temp_raw, temp_c)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Philips-AJ7010",
        "channel", "Channel", DATA_INT, channel,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
