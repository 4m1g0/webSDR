"""Shenzhen Calibeur Industries Wireless Thermometer RF-104 Temperature/Humidity sensor (aka Biltema Art. 84-056).

Ported from rtl_433 src/devices/calibeur.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

PWM with fixed rate and start bit; 5 times 21 bits separated by a start bit. Channel number is encoded into the
fractional temperature, temperature is offset by 41 C, odd parity.
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="calibeur_RF104", name="Calibeur RF-104 Sensor", modulation=OOK_PULSE_PWM, short_width=760,
        long_width=2240, reset_limit=3200, sync_width=1560,
        fields=["model", "id", "temperature_C", "humidity", "mic"])
def calibeur_rf104_decode(decoder, bitbuffer):
    b = bitbuffer.bb[1]
    b2 = bitbuffer.bb[2]

    # row [0] is empty due to sync bit
    # No need to decode/extract values for simple test
    # check for 0x00 and 0xff
    if (not b[0] and not b[1] and not b[2]) or (b[0] == 0xff and b[1] == 0xff and b[2] == 0xff):
        decoder.log(2, "calibeur_rf104_decode", "DECODE_FAIL_SANITY data all 0x00 or 0xFF")
        return DECODE_FAIL_SANITY

    bitbuffer.invert()  # b and b2 are views, they see the inverted data

    # Validate package (row [0] is empty due to sync bit)
    if bitbuffer.bits_per_row[1] != 21:  # Don't waste time on a long/short package
        return DECODE_ABORT_LENGTH

    if crc8(b, 3, 0x80, 0) == 0:  # It should be odd parity
        return DECODE_FAIL_MIC

    if b[0] != b2[0] or b[1] != b2[1] or b[2] != b2[2]:  # We want at least two messages in a row
        return DECODE_FAIL_SANITY

    bits = (b[0] & 0x80) >> 7  # [0]
    bits |= (b[0] & 0x40) >> 5  # [1]
    bits |= (b[0] & 0x20) >> 3  # [2]
    bits |= (b[0] & 0x10) >> 1  # [3]
    bits |= (b[0] & 0x08) << 1  # [4]
    bits |= (b[0] & 0x04) << 3  # [5]
    id_ = (bits // 10) & 0xFF
    temperature = f32(f32(bits % 10) * f32(0.1))

    bits = (b[0] & 0x02) << 3  # [4]
    bits |= (b[0] & 0x01) << 5  # [5]
    bits |= (b[1] & 0x80) >> 7  # [0]
    bits |= (b[1] & 0x40) >> 5  # [1]
    bits |= (b[1] & 0x20) >> 3  # [2]
    bits |= (b[1] & 0x10) >> 1  # [3]
    bits |= (b[1] & 0x08) << 3  # [6]
    temperature = f32(temperature + f32(f32(bits) - f32(41.0)))

    bits = (b[1] & 0x02) << 4  # [5]
    bits |= (b[1] & 0x01) << 6  # [6]
    bits |= (b[2] & 0x80) >> 7  # [0]
    bits |= (b[2] & 0x40) >> 5  # [1]
    bits |= (b[2] & 0x20) >> 3  # [2]
    bits |= (b[2] & 0x10) >> 1  # [3]
    bits |= (b[2] & 0x08) << 1  # [4]
    humidity = float(bits)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Calibeur-RF104",
        "id", "ID", DATA_INT, id_,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "humidity", "Humidity", DATA_FORMAT, "%.0f %%", DATA_DOUBLE, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
