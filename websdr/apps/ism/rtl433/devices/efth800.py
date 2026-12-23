"""Eurochron EFTH-800 temperature and humidity sensor.

Ported from rtl_433 src/devices/efth800.c (GPL-2.0-or-later), Copyright (c) 2020 Christian W. Zuckschwerdt.

Data layout: ?ccc iiii iiii iiii bntt tttt tttt ???? hhhh hhhh xxxx xxxx (channel, id, battery, sign, temperature,
BCD humidity, CRC-8 poly 0x31 init 0). An interleaved longer packet carries a DCF77 radio clock.
"""
from ..bit_util import crc8, f32, s16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="eurochron_efth800", name="Eurochron EFTH-800 temperature and humidity sensor",
        modulation=OOK_PULSE_PWM, short_width=250, long_width=500, sync_width=750, gap_limit=900,
        reset_limit=5500,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "mic", "radio_clock"])
def eurochron_efth800_decode(decoder, bitbuffer):
    bitbuffer.invert()

    # Look for clock packet
    dcf77_str = ""  # "2064-16-32T32:64:64"
    row = bitbuffer.find_repeated_row(2, 65)
    if row > 0:
        b = bitbuffer.bb[row]
        # ?1b CH:3d ID:12d 3b H?5d 2b M:6d 2b S:6d Y?7d D:5d M:4d CHK?8h 1x
        dcf77_hour = b[2] & 0x1f
        dcf77_min = b[3] & 0x3f
        dcf77_sec = b[4] & 0x3f
        dcf77_year = b[5] >> 1
        dcf77_day = ((b[5] & 0x01) << 4) | (b[6] & 0xf0) >> 4
        dcf77_mth = b[6] & 0x0f
        if not crc8(b, 8, 0x31, 0x00):
            dcf77_str = "%4d-%02d-%02dT%02d:%02d:%02d" % (dcf77_year + 2000, dcf77_mth, dcf77_day, dcf77_hour,
                                                         dcf77_min, dcf77_sec)

    # Remove long rows with unknown data
    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] > 49:
            bitbuffer.bits_per_row[row] = 0  # cancel row

    # Validation checks
    row = bitbuffer.find_repeated_row(2, 48)
    if row < 0:  # repeated rows?
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[row] > 49:  # 48 bits per row?
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]

    # No need to decode/extract values for simple test
    if b[0] == 0x00 and b[1] == 0x00 and b[2] == 0x00 and b[4] == 0x00:
        # data has been inverted at this point, originally it was 0xff
        decoder.log(2, "eurochron_efth800_decode", "DECODE_FAIL_SANITY data all 0xff")
        return DECODE_FAIL_SANITY

    if crc8(b, 6, 0x31, 0x00):
        return DECODE_FAIL_MIC  # crc mismatch

    # Extract data
    channel = (b[0] & 0x70) >> 4
    id_ = ((b[0] & 0x0f) << 8) | b[1]
    battery_low = b[2] >> 7
    temp_raw = s16((b[2] & 0x3f) << 10) | ((b[3] & 0xf0) << 2)  # sign-extend
    temp_c = f32((temp_raw >> 6) * f32(0.1))
    humidity = (b[4] >> 4) * 10 + (b[4] & 0xf)  # BCD

    data = data_make(
        "model", "", DATA_STRING, "Eurochron-EFTH800",
        "id", "", DATA_INT, id_,
        "channel", "", DATA_INT, channel + 1,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC",
        "radio_clock", "Radio Clock", DATA_COND, bool(dcf77_str), DATA_STRING, dcf77_str,
        None)
    decoder.output_data(data)
    return 1
