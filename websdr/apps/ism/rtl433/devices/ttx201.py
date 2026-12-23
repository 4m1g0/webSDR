"""Emos TTX201 Thermo Remote Sensor (also IROX ETS69 with DCF77 receiver for the EBR606C weather station).

Ported from rtl_433 src/devices/ttx201.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Manchester Encoding, pulse width: 500 us, interpacket gap width 1500 us. A complete message is 445 bits: a 17-bit
preamble of zeros followed by 8 packets of 54 bits (50 for the last one):

    ..LL LLKKKKKK IIIIIIII StttBCCC 0XXXTTTT TTTTTTTT MMMMMMMM JJJJ (temperature)
or  ..LL LLKKKKKK zyyyyyyy 0tttmmmm dddddHHH HHMMMMMM 0SSSSSS? JJJJ (date/time)

- K = 6-bit checksum, sum of nibbles 3-12; I = 8-bit sensor ID; S = startup; t = data type (000 temperature, 101 date/time)
- B = battery status; C = 3-bit channel; X = 3-bit packet index; T = 12-bit signed temperature * 10 in Celsius
- M = postmark; J = 4-bit packet separator, always 0xF
"""
from ..bit_util import add_nibbles, f32, s8, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device

MSG_PREAMBLE_BITS = 17
MSG_PACKET_MIN_BITS = 50
MSG_PACKET_BITS = 54
MSG_PACKET_POSTMARK = 0x14
MSG_MIN_ROWS = 2
MSG_MAX_ROWS = 10
MSG_PAD_BITS = (((MSG_PACKET_BITS // 8) + 1) * 8) - MSG_PACKET_BITS
MSG_PACKET_LEN = (MSG_PACKET_BITS + MSG_PAD_BITS) // 8
DATA_TYPE_TEMP = 0x00
DATA_TYPE_DATETIME = 0x05


def ttx201_decode(decoder, bitbuffer, row, bitpos):
    rowlen = bitbuffer.bits_per_row[row]

    if rowlen != MSG_PACKET_MIN_BITS and rowlen != MSG_PACKET_BITS:
        if row == 0:
            if rowlen < MSG_PREAMBLE_BITS:
                decoder.logf(2, "ttx201_decode", "Short preamble: %d bits (expected %d)", rowlen, MSG_PREAMBLE_BITS)
        elif row != bitbuffer.num_rows - 1 and rowlen == 1:
            decoder.logf(2, "ttx201_decode", "Wrong packet #%u length: %d bits (expected %d)", row, rowlen,
                         MSG_PACKET_BITS)
        return DECODE_ABORT_LENGTH

    b = bytearray(MSG_PACKET_LEN)
    bitbuffer.extract_bytes(row, bitpos + MSG_PAD_BITS, b, MSG_PACKET_BITS + MSG_PAD_BITS)

    # Aligned data: LLKKKKKK IIIIIIII S???BCCC ?XXXTTTT TTTTTTTT MMMMMMMM JJJJ
    chk = b[0] & 0x3f
    sum_ = add_nibbles(b[1:6], 5)
    data_type = (b[2] & 0x70) >> 4
    postmark = b[5]

    if decoder.verbose > 1:
        decoder.log(0, "ttx201_decode", "TTX201 received raw data")
        decoder.log_bitbuffer(0, "ttx201_decode", bitbuffer, "")
        decoder.logf(0, "ttx201_decode", "Data decoded: r  cs    K   ID    S   B  C  X    T    M     J\n")
        decoder.logf(0, "ttx201_decode", "%2u  %2d    %2d  %3d  0x%01x  %1d  %1d  %1d  %4d  0x%02x",
                     row, sum_, chk, b[1], (b[2] & 0xf0) >> 4, (b[2] & 0x08) >> 3, b[2] & 0x07, b[3] >> 4,
                     (s8((b[3] & 0x0f) << 4) << 4) | b[4], postmark)
        if rowlen == MSG_PACKET_BITS:
            decoder.logf(0, "ttx201_decode", "  0x%01x", b[6] >> 4)  # Packet separator
        decoder.log(0, "ttx201_decode", "")

    # reduce false positives
    if sum_ == 0:
        return DECODE_ABORT_EARLY

    if chk != (sum_ & 0x3f):
        decoder.logf(2, "ttx201_decode", "Packet #%u checksum error.", row)
        return DECODE_FAIL_MIC

    if data_type == DATA_TYPE_DATETIME:
        cest = b[1] & 0x80
        year = b[1] & 0x7f
        month = b[2] & 0x0f
        day = (b[3] & 0xf8) >> 3
        hour = (b[3] & 0x07) << 2 | (b[4] & 0xc0) >> 6
        minute = b[4] & 0x3f
        second = (b[5] & 0x7e) >> 1
        clock_str = "%04d-%02d-%02dT%02d:%02d:%02d %s" % (year + 2000, month, day, hour, minute, second,
                                                         "CEST" if cest else "CET")
        data = data_make(
            "model", "", DATA_STRING, "Emos-TTX201",
            "radio_clock", "Radio Clock", DATA_STRING, clock_str,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")
    else:  # temperature
        device_id = b[1]
        battery_low = int((b[2] & 0x08) != 0)  # if not zero, battery is low
        channel = (b[2] & 0x07) + 1
        temperature = s16(((b[3] & 0x0f) << 12) | (b[4] << 4))  # uses sign extend
        temperature_c = f32((temperature >> 4) * f32(0.1))
        data = data_make(
            "model", "", DATA_STRING, "Emos-TTX201",
            "id", "House Code", DATA_INT, device_id,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, int(not battery_low),
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature_c,
            "mic", "Integrity", DATA_STRING, "CHECKSUM")

    decoder.output_data(data)
    return 1


@device(key="ttx201", name="Emos TTX201 Temperature Sensor", modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=510,
        long_width=0, reset_limit=1700, tolerance=250,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "mic", "radio_clock"])
def ttx201_callback(decoder, bitbuffer):
    ret = 0
    events = 0

    if MSG_MIN_ROWS <= bitbuffer.num_rows <= MSG_MAX_ROWS:
        for row in range(bitbuffer.num_rows):
            ret = ttx201_decode(decoder, bitbuffer, row, 0)
            if ret > 0:
                events += ret
            if events and not decoder.verbose:
                return events  # for now, break after first successful message

    return events if events > 0 else ret
