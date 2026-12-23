"""Oregon Scientific SL109H decoder.

Ported from rtl_433 src/devices/oregon_scientific_sl109h.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Data layout (bits): AAAA CC HHHH HHHH TTTT TTTT TTTT SSSS IIII IIII
(4 bit nibble checksum, 2 bit channel code, 8 bit BCD humidity, 12 bit signed temperature x10, 4 bit status, 8 bit id).
"""
from ..bit_util import add_nibbles, f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="oregon_scientific_sl109h", name="Oregon Scientific SL109H Remote Thermal Hygro Sensor",
        modulation=OOK_PULSE_PPM, short_width=2000, long_width=4000, gap_limit=5000,
        reset_limit=10000,  # packet gap is 8900
        fields=["model", "id", "channel", "status", "temperature_C", "humidity", "mic"])
def oregon_scientific_sl109h_callback(decoder, bitbuffer):
    # A lone row that happens to pass the weak 4 bit checksum is a likely false positive; require it to repeat
    # identically at least once. find_repeated_row()'s min_bits is a >= threshold, so a longer row (e.g. Esperanza
    # EWS at 42 bits) must be excluded here.
    row_index = bitbuffer.find_repeated_row(2, 38)
    if row_index < 0 or bitbuffer.bits_per_row[row_index] != 38:
        return DECODE_ABORT_LENGTH

    msg = bitbuffer.bb[row_index]
    b = bytearray(5)

    # check id channel temperature humidity value not zero
    if not msg[0] and not msg[1] and not msg[2] and not msg[3]:
        decoder.log(2, "oregon_scientific_sl109h_callback", "DECODE_FAIL_SANITY data all 0x00")
        return DECODE_FAIL_SANITY

    chk = msg[0] >> 4

    # align the channel "half nibble"
    bitbuffer.extract_bytes(row_index, 2, b, 36)
    b[0] &= 0x3f

    # Prevent false positives from 'allzero': reject if Checksum channel humidity and temperature are all zero
    if chk == 0 and b[0] == 0 and b[1] == 0 and b[2] == 0:
        return DECODE_FAIL_SANITY

    sum_ = add_nibbles(b, 5) & 0xf
    if sum_ != chk:
        decoder.log_bitbuffer(2, "oregon_scientific_sl109h_callback", bitbuffer,
                              "Checksum error. Expected: %01x Calculated: %01x" % (chk, sum_))
        return DECODE_FAIL_MIC

    channel_code = b[0] >> 4
    if channel_code == 3:
        decoder.log(2, "oregon_scientific_sl109h_callback", "invalid channel code")
        return DECODE_FAIL_SANITY
    channel = channel_code if channel_code else 3

    # BCD humidity: reject invalid digits instead of reporting e.g. 150%.
    hum_tens = b[0] & 0x0f
    hum_ones = b[1] >> 4
    if hum_tens > 9 or hum_ones > 9:
        decoder.logf(2, "oregon_scientific_sl109h_callback", "invalid BCD humidity nibble: %x %x", hum_tens, hum_ones)
        return DECODE_FAIL_SANITY
    humidity = 10 * hum_tens + hum_ones

    # note: the cast only applies to the first term, as in the C source
    temp_raw = s16((b[1] & 0x0f) << 12) | (b[2] << 4)  # uses sign-extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))

    # reduce false positives by checking specified sensor range, this isn't great...
    if temp_c < -20 or temp_c > 60:
        decoder.logf(2, "oregon_scientific_sl109h_callback", "temperature sanity check failed: %.1f C", temp_c)
        return DECODE_FAIL_SANITY

    # there may be more specific information here; not currently certain what information is encoded here
    status = b[3] >> 4

    # changes when thermometer reset button is pushed/battery is changed
    id_ = ((b[3] & 0x0f) << 4) | (b[4] >> 4)

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Oregon-SL109H",
        "id", "Id", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "temperature_C", "Celsius", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "status", "Status", DATA_INT, status,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
