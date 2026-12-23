"""Conrad Electronics S3318P outdoor sensor.

Ported from rtl_433 src/devices/s3318p.c (GPL-2.0-or-later), Copyright (C) 2016 Martin Hauke, enhanced (C) 2019
Christian W. Zuckschwerdt <zany@triq.net>.

Largely the same as esperanza_ews, kedsum. Also NC-5849-913 from Pearl (FWS-310 station) and the ST389 sensor for ORIA
WA50 freezer thermometer. 40 bits (10 nibbles): 00 IIIIIIII ??CCTTTT TTTTTTTT HHHHHHHH WB??XXXX, temperature in degrees
F (12 bit, scaled by 10, offset 90), CRC-4.
"""
from ..bit_util import crc4, f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="s3318p",
        name="Conrad S3318P, FreeTec NC-5849-913 temperature humidity sensor, ORIA WA50 ST389 temperature sensor",
        modulation=OOK_PULSE_PPM, short_width=1900, long_width=3800, gap_limit=4400, reset_limit=9400,
        fields=["model", "id", "channel", "battery_ok", "button", "temperature_F", "humidity", "mic"])
def s3318p_callback(decoder, bitbuffer):
    b = bytearray(5)

    # ignore if two leading sync pulses (Esperanza EWS)
    if bitbuffer.bits_per_row[0] == 0 and bitbuffer.bits_per_row[1] == 0:
        return DECODE_ABORT_EARLY

    # the signal should have 6 repeats with a sync pulse between; require at least 4 received repeats
    r = bitbuffer.find_repeated_row(4, 42)
    if r < 0 or bitbuffer.bits_per_row[r] != 42:
        return DECODE_ABORT_LENGTH

    # remove the two leading 0-bits and align the data
    bitbuffer.extract_bytes(r, 2, b, 40)

    # No need to decode/extract values for simple test: check id channel temperature humidity value not zero
    if not b[0] and not b[1] and not b[2] and not b[3]:
        decoder.log(2, "s3318p_callback", "DECODE_FAIL_SANITY data all 0x00")
        return DECODE_FAIL_SANITY

    # CRC-4 poly 0x3, init 0x0 over 32 bits then XOR the next 4 bits
    crc = crc4(b, 4, 0x3, 0x0) ^ (b[4] >> 4)
    if crc != (b[4] & 0xf):
        return DECODE_FAIL_MIC

    id_ = b[0]
    channel = ((b[1] & 0x30) >> 4) + 1
    temp_raw = ((b[2] & 0x0f) << 8) | (b[2] & 0xf0) | (b[1] & 0x0f)
    temp_f = f32((temp_raw - 900) * f32(0.1))
    humidity = ((b[3] & 0x0f) << 4) | ((b[3] & 0xf0) >> 4)
    button = b[4] >> 7
    battery_low = (b[4] & 0x40) >> 6

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Conrad-S3318P",
        "id", "ID", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_F", "Temperature", DATA_FORMAT, "%.2f F", DATA_DOUBLE, temp_f,
        "humidity", "Humidity", DATA_COND, humidity != 0, DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "button", "Button", DATA_INT, button,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
