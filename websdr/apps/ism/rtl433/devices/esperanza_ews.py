"""Esperanza EWS-103 sensor on 433.92 MHz.

Ported from rtl_433 src/devices/esperanza_ews.c (GPL-2.0-or-later), Copyright (C) 2015 Alberts Saulitis,
Enhanced (C) 2019 Christian W. Zuckschwerdt <zany@triq.net>.

Largely the same as kedsum, s3318p. Frame structure:

    Byte:      0        1        2        3        4
    Type:   00 IIIIIIII ??CCTTTT TTTTTTTT HHHHHHHH FFFFXXXX
"""
from ..bit_util import crc4, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="esperanza_ews", name="Esperanza EWS", modulation=OOK_PULSE_PPM, short_width=2000, long_width=4000,
        gap_limit=4400, reset_limit=9400,
        fields=["model", "id", "channel", "battery_ok", "temperature_F", "humidity", "mic"])
def esperanza_ews_callback(decoder, bitbuffer):
    b = bytearray(5)

    # require two leading sync pulses
    if bitbuffer.bits_per_row[0] != 0 or bitbuffer.bits_per_row[1] != 0:
        return DECODE_FAIL_SANITY

    if bitbuffer.num_rows != 14:
        return DECODE_ABORT_LENGTH

    for row in range(2, bitbuffer.num_rows - 3, 2):
        if (bytes(bitbuffer.bb[row][:128]) != bytes(bitbuffer.bb[row + 2][:128])
                or bitbuffer.bits_per_row[row] != 42):
            return DECODE_FAIL_SANITY
    r = 2

    # remove the two leading 0-bits and align the data
    bitbuffer.extract_bytes(r, 2, b, 40)

    # CRC-4 poly 0x3, init 0x0 over 32 bits then XOR the next 4 bits
    crc = crc4(b, 4, 0x3, 0x0) ^ (b[4] >> 4)
    if crc != (b[4] & 0xf):
        return DECODE_FAIL_MIC

    device_id = b[0]
    channel = ((b[1] & 0x30) >> 4) + 1
    # Battery status is the 7th bit 0x40. 0 = normal, 1 = low
    battery_low = (b[4] & 0x40) == 0x40
    temp_raw = ((b[2] & 0x0f) << 8) | (b[2] & 0xf0) | (b[1] & 0x0f)
    temp_f = f32((temp_raw - 900) * f32(0.1))
    humidity = ((b[3] & 0x0f) << 4) | ((b[3] & 0xf0) >> 4)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Esperanza-EWS",
        "id", "ID", DATA_INT, device_id,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_F", "Temperature", DATA_FORMAT, "%.2f F", DATA_DOUBLE, temp_f,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
