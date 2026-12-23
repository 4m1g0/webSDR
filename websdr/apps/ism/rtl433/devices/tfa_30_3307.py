"""TFA 30.3307.02 wind sensor, part of TFA's "WeatherHub" product line.

Ported from rtl_433 src/devices/tfa_30_3307.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

An OOK return-to-zero inverted (RZI) coding: the signal is high almost all the time, with brief ~30 us low dips. Each
dip marks a 0-bit; the high duration between two dips is a whole multiple of ~167 us and counts that many consecutive
1-bits. The raw bits are then de-PSK'd, de-NRZS'd and G3RUH descrambled; the frame sync word is 0x4b2dd42b.
Frame: LL II II II II II II <payload> CC CC CC CC (CRC-32, poly 0x04c11db7).
"""
from ..bit_util import bitrow_get_bit, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_RZI)
from ..output import data_make
from ..registry import device


@device(key="tfa_30_3307", name="TFA 30.3307.02 Wind sensor", modulation=OOK_PULSE_RZI,
        short_width=30,  # dip marking a 0-bit
        long_width=167,  # one 1-bit period
        reset_limit=500, fields=["model", "id", "wind_dir_deg", "wind_avg_m_s", "wind_max_m_s", "mic"])
def tfa_30_3307_decode(decoder, bitbuffer):
    row = 0  # we expect a single row only
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    len_ = bitbuffer.bits_per_row[row]
    b = bitbuffer.bb[row]

    # De-PSK, de-NRZS, then G3RUH descramble the raw run-length-decoded bits, looking for the frame sync word.
    last_bit = 0
    psk = 0
    last_psk = 0
    nrzs = 0
    lfsr = 0
    sr = 0
    sr_cnt = -1

    rdata = bytearray(48)
    byte_cnt = 0

    i = 0
    while i < len_ and byte_cnt < len(rdata):
        bit = bitrow_get_bit(b, i)
        i += 1
        if bit == last_bit:
            psk = 1 - psk
        if psk == last_psk:
            nrzs = 1 - nrzs
        last_bit = bit
        last_psk = psk

        descrambled = nrzs ^ ((lfsr >> 16) & 1) ^ ((lfsr >> 11) & 1)
        lfsr = ((lfsr << 1) | nrzs) & 0xFFFFFFFF

        sr = ((sr >> 1) | (descrambled << 31)) & 0xFFFFFFFF

        if sr == 0x2bd42d4b:
            sr_cnt = 0
            rdata[0] = sr & 0xff
            rdata[1] = (sr >> 8) & 0xff
            rdata[2] = (sr >> 16) & 0xff
            byte_cnt = 3

        if sr_cnt == 0:
            rdata[byte_cnt] = (sr >> 24) & 0xff
            byte_cnt += 1
        if sr_cnt >= 0:
            sr_cnt = (sr_cnt + 1) & 7

    if byte_cnt < 12:
        return DECODE_ABORT_LENGTH

    plen = rdata[4]
    if plen < 11 or plen + 4 > byte_cnt:
        return DECODE_ABORT_LENGTH

    type_ = rdata[5]
    if type_ == 0x0b:
        crc_init = 0xe7720ae4  # wind sensor
    else:
        # Other TFA WeatherHub sensor types exist but are not decoded here.
        return DECODE_ABORT_EARLY

    # CRC-32, poly 0x04c11db7, bit by bit (no table).
    crc_calc = crc_init
    for i in range(4, plen):
        crc_calc ^= rdata[i] << 24
        for _ in range(8):
            crc_calc = ((crc_calc << 1) ^ 0x04c11db7) & 0xFFFFFFFF if (crc_calc & 0x80000000) \
                else (crc_calc << 1) & 0xFFFFFFFF
    crc_msg = (rdata[plen] << 24) | (rdata[plen + 1] << 16) | (rdata[plen + 2] << 8) | rdata[plen + 3]
    if crc_calc != crc_msg:
        return DECODE_FAIL_MIC

    id_ = 0
    for i in range(6):
        id_ = (id_ << 8) | rdata[5 + i]

    msg = rdata[11:]
    msg_len = plen - 11
    if msg_len < 7:
        return DECODE_FAIL_SANITY

    v = (msg[3] << 24) | (msg[4] << 16) | (msg[5] << 8) | msg[6]
    direction = f32(f32(22.5) * (v >> 28))
    speed = f32(((v >> 16) & 0xff) + 256 * ((v >> 25) & 1)) / f32(10.0)
    speed = f32(speed)
    gust = f32(f32(((v >> 8) & 0xff) + 256 * ((v >> 24) & 1)) / f32(10.0))

    id_str = "%06x%06x" % ((id_ >> 24) & 0xFFFFFFFF, id_ & 0xffffff)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "TFA-303307",
        "id", "", DATA_STRING, id_str,
        "wind_dir_deg", "Wind Direction", DATA_FORMAT, "%.1f", DATA_DOUBLE, direction,
        "wind_avg_m_s", "Wind Speed", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, speed,
        "wind_max_m_s", "Wind Gust", DATA_FORMAT, "%.1f m/s", DATA_DOUBLE, gust,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
