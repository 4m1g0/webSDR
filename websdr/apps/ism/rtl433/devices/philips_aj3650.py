"""Philips AJ3650 outdoor temperature sensor.

Ported from rtl_433 src/devices/philips_aj3650.c (GPL-2.0-or-later), Copyright (C) 2017 Chris Coffey <kpuc@sdf.org>.

Used with various Philips clock radios (tested on AJ3650). A complete message is 112 bits: 4-bit preamble, 4-bit
separator, 32-bit data packet repeated 3 times (0001cccc tttttttt tt000000 0b0?ssss, non-standard CRC-4 poly 0x9 init 1).
"""
from ..bit_util import crc4, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

PHILIPS_BITLEN = 112
PHILIPS_PACKETLEN = 4
PHILIPS_STARTNIBBLE = 0x0

# Map channel values to their real-world counterparts
_CHANNEL_MAP = [2, 0, 1, 0, 3]


@device(key="philips_aj3650", name="Philips outdoor temperature sensor (type AJ3650)", modulation=OOK_PULSE_PWM,
        short_width=2000, long_width=6000, reset_limit=30000,
        fields=["model", "channel", "battery_ok", "temperature_C"])
def philips_aj3650_decode(decoder, bitbuffer):
    packet = bytearray(PHILIPS_PACKETLEN)

    # Invert the data bits
    bitbuffer.invert()

    # Correct number of rows?
    if bitbuffer.num_rows != 1:
        decoder.logf(2, "philips_aj3650_decode", "wrong number of rows (%d)", bitbuffer.num_rows)
        return DECODE_ABORT_EARLY

    # Correct bit length?
    if bitbuffer.bits_per_row[0] != PHILIPS_BITLEN:
        decoder.logf(2, "philips_aj3650_decode", "wrong number of bits (%d)", bitbuffer.bits_per_row[0])
        return DECODE_ABORT_LENGTH

    bb = bitbuffer.bb[0]

    # Correct start sequence?
    if (bb[0] >> 4) != PHILIPS_STARTNIBBLE:
        decoder.log(2, "philips_aj3650_decode", "wrong start nibble")
        return DECODE_ABORT_EARLY

    # Compare and combine the 3 repeated packets, with majority wins
    for i in range(PHILIPS_PACKETLEN):
        a = bb[i + 1]  # First packet - on byte boundary
        b = ((bb[i + 5] << 4) | ((bb[i + 6] >> 4) & 0xf)) & 0xFF  # Second packet - not on byte boundary
        c = bb[i + 10]  # Third packet - on byte boundary

        packet[i] = (a & b) | (b & c) | (a & c)

    # If debug enabled, print the combined majority-wins packet
    decoder.log_bitrow(2, "philips_aj3650_decode", packet, PHILIPS_PACKETLEN * 8, "combined packet")

    # Correct CRC?
    c_crc = crc4(packet, PHILIPS_PACKETLEN, 0x9, 1)  # Including the CRC nibble
    if 0 != c_crc:
        decoder.logf(1, "philips_aj3650_decode", "CRC failed, calculated %x", c_crc)
        return DECODE_FAIL_MIC

    # Message validated, now parse the data

    # Channel
    channel = packet[0] & 0x0f
    if channel >= len(_CHANNEL_MAP):
        channel = 0
    else:
        channel = _CHANNEL_MAP[channel]

    # Temperature
    temp_raw = (packet[1] << 2) | (packet[2] >> 6)
    temperature = f32((temp_raw - 500) * f32(0.1))

    # Battery status
    battery_low = packet[PHILIPS_PACKETLEN - 1] & 0x40

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Philips-Temperature",
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature))
    return 1
