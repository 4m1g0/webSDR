"""Companion WTR001 Temperature Sensor.

Ported from rtl_433 src/devices/companion_wtr001.c (GPL-2.0-or-later), Copyright (C) 2019 Karl Lohner <klohner@thespill.com>.

PWM, 14 bits (DDDDDXTT TTTTTP): 5 bit fractional part, fixed bit, 7 bit whole temperature (offset 41 C), odd parity.
"""
from ..bit_util import f32, parity_bytes, reverse8
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

MYDEVICE_BITLEN = 14
MYDEVICE_MINREPEATS = 3


@device(key="companion_wtr001", name="Companion WTR001 Temperature Sensor", modulation=OOK_PULSE_PWM,
        short_width=732, long_width=2196, gap_limit=4000, reset_limit=8000, sync_width=1464,
        fields=["model", "temperature_C", "mic"])
def companion_wtr001_decode(decoder, bitbuffer):
    fn = "companion_wtr001_decode"
    r = bitbuffer.find_repeated_row(MYDEVICE_MINREPEATS, MYDEVICE_BITLEN)
    if r < 0 or bitbuffer.bits_per_row[r] != 14:
        return DECODE_ABORT_LENGTH

    b = bytearray(2)
    bitbuffer.extract_bytes(r, 0, b, 14)

    # Invert these 14 bits, PWM with short pulse is 0, long pulse is 1
    b[0] = ~b[0] & 0xFF
    b[1] = ~b[1] & 0xfc

    # Make sure bit 5 is not set
    if (b[0] & 0x04) == 0x04:
        decoder.log(2, fn, "Fixed Bit set (and it shouldn't be)")
        return DECODE_FAIL_SANITY

    # Parity check (must be ODD)
    if not parity_bytes(b, 2):
        decoder.log(2, fn, "parity check failed (should be ODD)")
        return DECODE_FAIL_MIC

    # Get the tenth of a degree C as bits 0,1,2,3,4 reversed, minus 0x0a
    temp_tenth_raw = reverse8(b[0] & 0xf8)
    if temp_tenth_raw < 0x0a:
        decoder.logf(2, fn, "Temperature Degree Tenth too low (%d - 10 is less than 0)", temp_tenth_raw)
        return DECODE_FAIL_SANITY
    if temp_tenth_raw > 0x13:
        decoder.logf(2, fn, "Temperature Degree Tenth too high (%d - 10 is greater than 9)", temp_tenth_raw)
        return DECODE_FAIL_SANITY
    temp_tenth_raw -= 0x0a

    # Shift these 7 bits around into the right order: bin2dec(bits 12,7,6,11,10,9,8)
    temp_whole_raw = (reverse8(b[1] & 0xf0) | (reverse8(b[0] & 0x03) >> 2) | ((b[1] & 0x08) << 3)) & 0xFF
    if temp_whole_raw < 11:
        decoder.logf(2, fn, "Whole part of Temperature is too low (%d - 41 is less than -30)", temp_whole_raw)
        return DECODE_FAIL_SANITY
    if temp_whole_raw > 111:
        decoder.logf(2, fn, "Whole part of Temperature is too high (%d - 41 is greater than 70)", temp_whole_raw)
        return DECODE_FAIL_SANITY

    # Add whole temperature part to (tenth temperature part / 10), then subtract 41 for final temperature reading
    temperature = f32(f32(temp_whole_raw + f32(temp_tenth_raw * f32(0.1))) - f32(41.0))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Companion-WTR001",
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "mic", "Integrity", DATA_STRING, "PARITY"))
    return 1
