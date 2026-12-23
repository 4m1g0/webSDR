"""Bresser Thermo-/Hygro-Sensor Explore Scientific ST1005H (Bresser 3CH 7009984).

Ported from rtl_433 src/devices/bresser_st1005h.c (GPL-2.0-or-later), Copyright (C) 2024 David Kalnischkies <david@kalnischkies.de>.

38 bits repeated: 0IIIIIII ILBCCTTT TTTTTTTT THHHHHHH XXXXXX (prefix null bit, id, low battery, button, channel,
temperature C x10, humidity, nibble sum checksum).
"""
from ..bit_util import add_nibbles, s16
from ..bitbuffer import bitrow_get_bit
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="bresser_st1005h", name="Bresser Thermo-/Hygro-Sensor Explore Scientific ST1005H",
        modulation=OOK_PULSE_PPM, short_width=2500, long_width=4500, gap_limit=4500, reset_limit=10000,
        fields=["model", "id", "channel", "battery_ok", "button", "temperature_C", "humidity", "mic"])
def bresser_st1005h_decode(decoder, bitbuffer):
    fn = "bresser_st1005h_decode"
    r = bitbuffer.find_repeated_row(3, 38)
    if r < 0 or bitbuffer.bits_per_row[r] > 38:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[r]

    if bitrow_get_bit(b, 0) != 0:
        decoder.log(1, fn, "prefix null bit is not null")
        return DECODE_FAIL_SANITY

    msg = bytearray(4)
    bitbuffer.extract_bytes(r, 1, msg, 4 * 8)
    msg[3] &= 0xfe  # remove last bit, it is part of the checksum
    chk = b[4] >> 2
    sum_ = add_nibbles(msg, 4)

    # reduce false positives
    if sum_ == 0:
        return DECODE_ABORT_EARLY

    if chk != (sum_ & 0x3f):
        decoder.log(1, fn, "checksum error")
        return DECODE_FAIL_MIC

    id_ = msg[0]
    battery_low = msg[1] >> 7
    button = (msg[1] >> 6) & 0x1
    channel = ((msg[1] >> 4) & 0x3) + 1
    temp_raw = s16(((msg[1] & 0xf) << 12) | (msg[2] << 4))  # uses sign-extend from 12 bit
    temp_c = (temp_raw >> 4) * 0.1
    humidity = msg[3] >> 1

    if channel >= 4 or humidity > 110 or temp_c < -30.0 or temp_c > 160.0:
        decoder.log(1, fn, "data error")
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Bresser-ST1005H",
        "id", "Id", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "button", "Button", DATA_INT, button,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
