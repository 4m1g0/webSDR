"""Maverick XR-30 BBQ Sensor.

Ported from rtl_433 src/devices/maverick_xr30.c (GPL-2.0-or-later), Copyright (C) 2022 jbfunk, derived from the
Maverick ET-73x decoder, Copyright (C) 2016 gismo2004.

104 bits: 32 bit preamble 0xaaaaaaaa, 32 bit sync 0xd391d391 (7 or 8 bits shifted for analysis), 4 bit state, 10 bit
temp1, 10 bit temp2 (offset 532), 16 bit digest (lfsr gen 0x8810 init 0x0d42).
"""
from ..bit_util import lfsr_digest16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="maverick_xr30", name="Maverick XR-30 BBQ Sensor", modulation=FSK_PULSE_PCM, short_width=360,
        long_width=360, reset_limit=4096,
        fields=["model", "id", "status", "temperature_1_C", "temperature_2_C", "mic"])
def maverick_xr30_callback(decoder, bitbuffer):
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    # check correct data length
    if bitbuffer.bits_per_row[0] != 104:  # 104 bits
        return DECODE_ABORT_LENGTH

    b = bytearray(12)
    # check for correct preamble/sync (0xaaaaaad391d391)
    if bitbuffer.bb[0][0] == 0x55:
        bitbuffer.extract_bytes(0, 7, b, 12 * 8)  # shift in case first bit was not received properly
    elif bitbuffer.bb[0][0] == 0xaa:
        bitbuffer.extract_bytes(0, 8, b, 12 * 8)  # shift in case first bit was received properly
    else:
        return DECODE_ABORT_EARLY  # preamble/sync missing
    if b[0] != 0xaa or b[1] != 0xaa or b[2] != 0xaa or b[3] != 0xd3 or b[4] != 0x91 or b[5] != 0xd3 or b[6] != 0x91:
        return DECODE_ABORT_EARLY  # preamble/sync missing

    sync = (b[3] << 24) | (b[4] << 16) | (b[5] << 8) | b[6]
    flags = (b[7] & 0xf0) >> 4
    temp1 = ((b[7] & 0x0f) << 6) | ((b[8] & 0xfc) >> 2)
    temp2 = ((b[8] & 0x03) << 8) | b[9]
    digest = (b[10] << 8) | b[11]

    temp1_c = temp1 - 532.0
    temp2_c = temp2 - 532.0

    status = "unknown"
    if flags == 0:
        status = "default"
    elif flags == 5:
        status = "init"

    # digest is used to represent a session. This means, we get a new id if a reset or battery exchange is done.
    id_ = lfsr_digest16(b[7:], 3, 0x8810, 0x0d42) ^ digest

    decoder.logf(1, "maverick_xr30_callback", "sync %08x, flags %x, t1 %d, t2 %d", sync, flags, temp1, temp2)
    decoder.logf(1, "maverick_xr30_callback", "digest %04x, chk_data %02x%02x%02x, digest xor'ed: %04x", digest,
                 b[7], b[8], b[9], id_)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Maverick-XR30",
        "id", "Session_ID", DATA_INT, id_,
        "status", "Status", DATA_STRING, status,
        "temperature_1_C", "TemperatureSensor1", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp1_c,
        "temperature_2_C", "TemperatureSensor2", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp2_c))
    return 1
