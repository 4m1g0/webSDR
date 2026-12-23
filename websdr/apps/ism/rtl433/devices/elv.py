"""ELV EM 1000 and ELV WS 2000 weather sensors.

Ported from rtl_433 src/devices/elv.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors;
KS200/KS300 addition Copyright (C) 2022 Jan Schmidt.

ELV WS 2000 is based on http://www.dc3yc.privat.t-online.de/protocol.htm (bit length 1220.7 us, 4-bit nibbles
followed by a 1 bit, LSB first, XOR check nibble and sum nibble). The EM 1000 decoder is based on fs20.c.
"""
from ..bit_util import f32
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


def ad_pop(bb, bits, bit):
    val = 0
    for i in range(bits):
        byte_no = (bit + i) // 8
        bit_no = 7 - ((bit + i) % 8)
        if bb[byte_no] & (1 << bit_no):
            val = val | (1 << i)
    return val


@device(key="elv_em1000", name="ELV EM 1000", modulation=OOK_PULSE_PPM, short_width=500, long_width=1000,
        gap_limit=7250, reset_limit=30000, disabled=1,
        fields=["model", "id", "seq", "total", "current", "peak"])
def em1000_callback(decoder, bitbuffer):
    """ELV EM 1000 decoder, based on fs20.c."""
    bb = bitbuffer.bb
    dec = [0] * 10
    bit = 18  # preamble
    bb_p = [0] * 14
    checksum_calculated = 0

    # check and combine the 3 repetitions
    for i in range(14):
        if bb[0][i] == bb[1][i] or bb[0][i] == bb[2][i]:
            bb_p[i] = bb[0][i]
        elif bb[1][i] == bb[2][i]:
            bb_p[i] = bb[1][i]
        else:
            return DECODE_ABORT_EARLY

    # read 9 bytes with stopbit ...
    for i in range(9):
        dec[i] = ad_pop(bb_p, 8, bit)
        bit += 8
        stopbit = ad_pop(bb_p, 1, bit)
        bit += 1
        if not stopbit:
            return DECODE_ABORT_EARLY
        checksum_calculated ^= dec[i]

    # Read checksum
    checksum_received = ad_pop(bb_p, 8, bit)
    if checksum_received != checksum_calculated:
        return DECODE_FAIL_MIC

    # based on 15_CUL_EM.pm
    code = dec[1]
    seqno = dec[2]
    total = dec[3] | dec[4] << 8
    current = dec[5] | dec[6] << 8
    peak = dec[7] | dec[8] << 8

    data = data_make(
        "model", "", DATA_STRING, "ELV-EM1000",
        "id", "", DATA_INT, code,
        "seq", "", DATA_INT, seqno,
        "total", "", DATA_INT, total,
        "current", "", DATA_INT, current,
        "peak", "", DATA_INT, peak,
        None)
    decoder.output_data(data)
    return 1


_WS2000_TYPES = ["!AS3", "AS2000/ASH2000/S2000/S2001A/S2001IA/ASH2200/S300IA", "!S2000R", "!S2000W",
                 "S2001I/S2001ID", "!S2500H", "!Pyrano", "KS200/KS300"]
_WS2000_LENGTH = [5, 8, 5, 8, 12, 9, 8, 14, 8, 0, 0, 0, 0, 0, 0, 0]


@device(key="elv_ws2000", name="ELV WS 2000", modulation=OOK_PULSE_PWM, short_width=366, long_width=854,
        reset_limit=1000, disabled=1,
        fields=["model", "id", "subtype", "temperature_C", "humidity", "pressure_hPa", "wind_avg_km_h",
                "rain_count", "rain_mm", "is_raining", "unknown"])
def ws2000_callback(decoder, bitbuffer):
    """ELV WS 2000 (KS200/KS300 included), see the C source for the protocol description."""
    bb = bitbuffer.bb
    dec = [0] * 16
    nibbles = 0
    bit = 11  # preamble
    check_calculated = 0
    sum_calculated = 0

    dec[0] = ad_pop(bb[0], 4, bit)
    bit += 4
    stopbit = ad_pop(bb[0], 1, bit)
    bit += 1
    if not stopbit:
        decoder.log(1, "ws2000_callback", "!stopbit")
        return DECODE_ABORT_EARLY
    check_calculated ^= dec[0]
    sum_calculated = (sum_calculated + dec[0]) & 0xFF

    # read nibbles with stopbit ...
    for i in range(1, _WS2000_LENGTH[dec[0]] + 1):
        dec[i] = ad_pop(bb[0], 4, bit)
        bit += 4
        stopbit = ad_pop(bb[0], 1, bit)
        bit += 1
        if not stopbit:
            decoder.logf(1, "ws2000_callback", "!stopbit %d", bit)
            return DECODE_ABORT_EARLY
        check_calculated ^= dec[i]
        sum_calculated = (sum_calculated + dec[i]) & 0xFF
        nibbles += 1

    decoder.log_bitrow(1, "ws2000_callback", bytearray(dec), nibbles * 8, "")

    if check_calculated:
        decoder.logf(1, "ws2000_callback", "check_calculated (%d) != 0", check_calculated)
        return DECODE_FAIL_MIC

    # Read sum
    sum_received = ad_pop(bb[0], 4, bit)
    sum_calculated = (sum_calculated + 5) & 0xFF
    sum_calculated &= 0xF
    if sum_received != sum_calculated:
        decoder.logf(1, "ws2000_callback", "sum_received (%d) != sum_calculated (%d)", sum_received, sum_calculated)
        return DECODE_FAIL_MIC

    subtype = _WS2000_TYPES[dec[0]] if dec[0] <= 7 else "?"
    code = dec[1] & 7
    temp = f32((f32(-1.0) if (dec[1] & 8) else f32(1.0)) * f32(dec[4] * 10 + dec[3] + f32(dec[2] * f32(0.1))))
    humidity = f32(dec[7] * 10 + dec[6] + f32(dec[5] * f32(0.1)))
    pressure = 0
    is_ksx00 = 0
    it_rains = 0
    wind = 0.0
    rainsum = 0
    unknown = 0

    if dec[0] == 4:
        pressure = 200 + dec[10] * 100 + dec[9] * 10 + dec[8]

    if dec[0] == 7:
        is_ksx00 = 1
        it_rains = 1 if (dec[1] & 2) else 0
        humidity = f32(dec[6] * 10 + dec[5])
        wind = f32(dec[9] * 10 + dec[8] + f32(dec[7] * f32(0.1)))
        rainsum = (dec[12] << 8) + (dec[11] << 4) + dec[10]
        unknown = dec[13]

    data = data_make(
        "model", "", DATA_STRING, "ELV-WS2000",
        "subtype", "", DATA_STRING, subtype,
        "id", "", DATA_INT, code,
        "temperature_C", "", DATA_FORMAT, "%.1f C", DATA_DOUBLE, float(temp),
        "humidity", "", DATA_FORMAT, "%.1f %%", DATA_DOUBLE, float(humidity),
        "pressure_hPa", "", DATA_COND, pressure, DATA_FORMAT, "%d hPa", DATA_INT, pressure,
        # KS200 / KS300
        "wind_avg_km_h", "", DATA_COND, is_ksx00, DATA_FORMAT, "%.1f km/h", DATA_DOUBLE, float(wind),
        "rain_count", "", DATA_COND, is_ksx00, DATA_FORMAT, "%d", DATA_INT, rainsum,
        "rain_mm", "", DATA_COND, is_ksx00, DATA_FORMAT, "%.1f mm", DATA_DOUBLE, float(rainsum) * 0.295,
        "is_raining", "", DATA_COND, is_ksx00, DATA_FORMAT, "%d", DATA_INT, it_rains,
        "unknown", "", DATA_COND, is_ksx00, DATA_FORMAT, "%d", DATA_INT, unknown,
        None)
    decoder.output_data(data)
    return 1
