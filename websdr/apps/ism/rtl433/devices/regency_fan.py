"""Decoder for Regency fan remotes.

Ported from rtl_433 src/devices/regency_fan.c (GPL-2.0-or-later), Copyright (C) 2020-2022 David E. Tiller.

OOK_PULSE_PWM; start pulse followed by bursts of 20 bits (repeated up to 11 times, 4 identical repeats required).
The data is inverted and reflected: channel (4 bit), command (4 bit), value (8 bit), 4 bit nibble-sum checksum.
"""
from ..bit_util import add_nibbles, reflect_bytes
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

COMMAND_NAMES = ("invalid", "fan_speed", "fan_speed", "invalid", "light_intensity", "light_delay", "fan_direction",
                 "invalid", "invalid", "invalid", "invalid", "invalid", "invalid", "invalid", "invalid", "invalid")


@device(key="regency_fan", name="Regency Ceiling Fan Remote (-f 303.75M to 303.96M)", modulation=OOK_PULSE_PWM,
        short_width=580, long_width=976, gap_limit=8000, reset_limit=14000,
        fields=["model", "type", "channel", "command", "value", "mic"])
def regency_fan_decode(decoder, bitbuffer):
    fn = "regency_fan_decode"
    bitbuffer.invert()

    # Require 4 identical repeats instead of decoding every row, to reject coincidental collisions.
    row = bitbuffer.find_repeated_row(4, 21)
    if row < 0:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] != 21:
        decoder.logf(2, fn, "Expected 21 bits, got %d.", bitbuffer.bits_per_row[row])
        return DECODE_ABORT_LENGTH

    # Row is 1 start bit + 20 data bits; extract_bytes' own end-of-length masking zero-pads the last 4 bits.
    bytes_ = bytearray(3)
    bitbuffer.extract_bytes(row, 1, bytes_, 20)
    reflect_bytes(bytes_, 3)

    # Calculate nibble sum and compare
    checksum = add_nibbles(bytes_, 2) & 0x0f
    if checksum != bytes_[2]:  # Sum is in byte 2
        decoder.logf(2, fn, "Checksum failure: expected %x, got %x", bytes_[2], checksum)
        return DECODE_FAIL_MIC

    command = bytes_[0] >> 4  # Command and Channel are in byte 0
    channel = ~bytes_[0] & 0x0f
    value = bytes_[1]  # Value is in byte 1

    if command == 1:  # 1 is the command to STOP
        value_string = "stop"
    elif command == 2:  # fan speed, documented range 0x01-0x07
        if value < 0x01 or value > 0x07:
            decoder.logf(2, fn, "Implausible fan speed value: %d", value)
            return DECODE_FAIL_SANITY
        value_string = "speed %d" % value
    elif command == 4:  # light intensity, documented range 0x00-0xc3 (99% full)
        if value > 0xc3:
            decoder.logf(2, fn, "Implausible light intensity value: %d", value)
            return DECODE_FAIL_SANITY
        value_string = "%d %%" % value
    elif command == 5:  # light delay, only 0x00 (off) and 0x01 (on) are documented
        if value != 0x00 and value != 0x01:
            decoder.logf(2, fn, "Implausible light delay value: %d", value)
            return DECODE_FAIL_SANITY
        value_string = "off" if value == 0 else "on"
    elif command == 6:  # fan direction, only 0x07 and 0x83 are documented
        if value != 0x07 and value != 0x83:
            decoder.logf(2, fn, "Implausible fan direction value: %d", value)
            return DECODE_FAIL_SANITY
        value_string = "clockwise" if value == 0x07 else "counter-clockwise"
    else:
        decoder.logf(2, fn, "Unknown command: %d", command)
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Regency-Remote",
        "channel", "", DATA_INT, channel,
        "command", "", DATA_STRING, COMMAND_NAMES[command],
        "value", "", DATA_STRING, value_string,
        "mic", "", DATA_STRING, "CHECKSUM"))
    return 1
