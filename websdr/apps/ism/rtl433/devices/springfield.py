"""Springfield Temperature and Soil Moisture.

Ported from rtl_433 src/devices/springfield.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, s16, xor_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="springfield", name="Springfield Temperature and Soil Moisture", modulation=OOK_PULSE_PPM,
        short_width=2000, long_width=4000, gap_limit=5000, reset_limit=9200,
        priority=10,  # Alecto collision, if Alecto checksum is correct it's not Springfield-Soil
        fields=["model", "id", "channel", "battery_ok", "transmit", "temperature_C", "moisture", "button", "mic"])
def springfield_decode(decoder, bitbuffer):
    # require a row repeated at least 3 times (real transmissions repeat several times)
    row = bitbuffer.find_repeated_row(3, 36)
    if row < 0:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[row] != 36 and bitbuffer.bits_per_row[row] != 37:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]
    tmp_data = (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]
    if tmp_data == 0xffffffff or tmp_data == 0:
        return DECODE_ABORT_EARLY

    chk = xor_bytes(b, 4)  # sum nibble 0-7
    chk = (chk >> 4) ^ (chk & 0x0f)  # fold to nibble
    if chk != 0:
        return DECODE_FAIL_MIC

    sid = b[0]
    battery = (b[1] >> 7) & 1
    button = (b[1] >> 6) & 1
    channel = ((b[1] >> 4) & 0x03) + 1
    temp = s16(((b[1] & 0x0f) << 12) | (b[2] << 4))  # uses sign extend
    temp_c = f32((temp >> 4) * f32(0.1))
    moisture = (b[3] >> 4) * 10  # Moisture level is 0-10

    # reduce false positives by checking specified sensor range, this isn't great...
    if temp_c < -30 or temp_c > 70:
        decoder.logf(2, "springfield_decode", "temperature sanity check failed: %.1f C", temp_c)
        return DECODE_FAIL_SANITY
    if moisture > 100:
        decoder.logf(2, "springfield_decode", "moisture sanity check failed: %d %%", moisture)
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Springfield-Soil",
        "id", "SID", DATA_INT, sid,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery),
        "transmit", "Transmit", DATA_STRING, "MANUAL" if button else "AUTO",  # TODO: delete this
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "moisture", "Moisture", DATA_FORMAT, "%d %%", DATA_INT, moisture,
        "button", "Button", DATA_INT, button,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
