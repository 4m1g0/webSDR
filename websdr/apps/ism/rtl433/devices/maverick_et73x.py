"""Maverick ET-73x BBQ Sensor.

Ported from rtl_433 src/devices/maverick_et73x.c (GPL-2.0-or-later), Copyright (C) 2016 gismo2004.

FCC-Id: TKCET-733. 26 nibbles (104 raw half-bits, Manchester coded): 12 bit preamble 0xfa8, 4 bit device state,
10 bit temp1, 10 bit temp2 (degree C, offset 532), 16 bit digest (lfsr gen 0x8810 init 0xdd38).
"""
from ..bit_util import lfsr_digest16
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_SANITY, OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="maverick_et73x", name="Maverick ET-732/733 BBQ Sensor", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=230, long_width=0, reset_limit=4000,
        fields=["model", "id", "status", "temperature_1_C", "temperature_2_C", "mic"])
def maverick_et73x_callback(decoder, bitbuffer):
    mc = BitBuffer()

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    # check correct data length
    if bitbuffer.bits_per_row[0] != 104:  # 104 raw half-bits, 52 bits payload
        return DECODE_ABORT_LENGTH

    # check for correct preamble (0x55666a)
    if bitbuffer.bb[0][0] != 0x55 or bitbuffer.bb[0][1] != 0x66 or bitbuffer.bb[0][2] != 0x6a:
        return DECODE_ABORT_EARLY  # preamble missing

    # decode the inner manchester encoding
    bitbuffer.manchester_decode(0, 0, mc, 104)

    # we require 7 bytes 13 nibble rounded up (b[6] highest reference below)
    if mc.bits_per_row[0] < 52:
        return DECODE_FAIL_SANITY  # manchester_decode fail

    b = mc.bb[0]
    pre = (b[0] << 4) | ((b[1] & 0xf0) >> 4)
    flags = b[1] & 0x0f
    temp1 = (b[2] << 2) | ((b[3] & 0xc0) >> 6)
    temp2 = ((b[3] & 0x3f) << 4) | ((b[4] & 0xf0) >> 4)
    digest = ((b[4] & 0x0f) << 12) | (b[5] << 4) | (b[6] >> 4)

    temp1_c = temp1 - 532.0
    temp2_c = temp2 - 532.0

    status = "unknown"
    if flags == 2:
        status = "default"
    elif flags == 7:
        status = "init"

    chk = bytearray(3)
    mc.extract_bytes(0, 12, chk, 24)

    # digest is used to represent a session. This means, we get a new id if a reset or battery exchange is done.
    id_ = lfsr_digest16(chk, 3, 0x8810, 0xdd38) ^ digest

    decoder.logf(1, "maverick_et73x_callback", "pre %03x, flags %x, t1 %d, t2 %d", pre, flags, temp1, temp2)
    decoder.logf(1, "maverick_et73x_callback", "digest %04x, chk_data %02x%02x%02x, digest xor'ed: %04x", digest,
                 chk[0], chk[1], chk[2], id_)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Maverick-ET73x",
        "id", "Session_ID", DATA_INT, id_,
        "status", "Status", DATA_STRING, status,
        "temperature_1_C", "TemperatureSensor1", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp1_c,
        "temperature_2_C", "TemperatureSensor2", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp2_c))
    return 1
