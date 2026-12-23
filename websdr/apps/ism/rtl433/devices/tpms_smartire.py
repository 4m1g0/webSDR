"""SmarTire TPMS sensor (SmarTire Vantage / Aston Martin DB9 protocol, from 1/2005 till 12/2011).

Ported from rtl_433 src/devices/tpms_smartire.c (GPL-2.0-or-later), Copyright (C) 2024 Bruno OCTAU (ProfBoc75).

OOK PCM and differential Manchester coded, 10 messages at a time (pressure message followed by temperature message, each
repeated 5 times). Preamble/syncword 0x32b4, 6 bytes message:

    VV MMII II II FF CC

- VV: pressure (offset 40, scale 2.5) if message type = 0, temperature (offset 40) if message type = 1
- C: CRC-7, poly 0x45, init 0x6f
"""
from ..bit_util import crc7, f32
from ..bitbuffer import BitBuffer
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="tpms_smartire", name="SmarTire TPMS sensor, Aston Martin/Vantage DB9 protocol", modulation=OOK_PULSE_PCM,
        short_width=167, long_width=167, reset_limit=1000,
        fields=["model", "type", "id", "pressure_kPa", "temperature_C", "inflate", "flags", "mic"])
def tpms_smartire_decode(decoder, bitbuffer):
    decoded = BitBuffer()
    preamble_pattern = b"\x32\xb4"
    len_msg = 6
    pressure_kpa = 0.0
    temperature_c = 0

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    pos = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)
    if pos >= bitbuffer.bits_per_row[0]:
        decoder.logf(1, "tpms_smartire_decode", "Preamble not found")
        return DECODE_ABORT_EARLY

    decoder.log_bitrow(1, "tpms_smartire_decode", bitbuffer.bb[0], bitbuffer.bits_per_row[0], "MSG")
    bitbuffer.differential_manchester_decode(0, pos + len(preamble_pattern) * 8, decoded, len_msg * 8)
    decoder.log_bitrow(1, "tpms_smartire_decode", decoded.bb[0], decoded.bits_per_row[0], "DMC")

    # check msg length
    if decoded.bits_per_row[0] < (len_msg * 8) - 1:  # always missing last bit
        decoder.logf(1, "tpms_smartire_decode", "Too short")
        return DECODE_ABORT_LENGTH

    b = decoded.bb[0]

    # verify checksum
    if crc7(b, len_msg, 0x45, 0x6f):
        decoder.logf(1, "tpms_smartire_decode", "crc error")
        return DECODE_FAIL_MIC  # crc mismatch

    id_ = ((b[1] & 0x3f) << 16) | (b[2] << 8) | b[3]
    msg_type = (b[1] & 0xc0) >> 6
    value = b[0] - 40

    if msg_type == 0:  # pressure
        pressure_kpa = f32(value * 2.5)
    elif msg_type == 1:  # temperature
        temperature_c = value
    else:
        decoder.logf(1, "tpms_smartire_decode", "Unknown message type %x", msg_type)
        return DECODE_ABORT_EARLY

    inflate = (b[4] & 0x80) >> 7
    flags = b[4] & 0x7f

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "SmarTire-AM",  # Aston Martin model
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_INT, id_,
        "pressure_kPa", "Pressure", DATA_COND, msg_type == 0, DATA_FORMAT, "%.1f kPa", DATA_DOUBLE, pressure_kpa,
        "temperature_C", "Temperature", DATA_COND, msg_type == 1, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
        float(temperature_c),
        "inflate", "Inflate", DATA_COND, inflate == 1, DATA_INT, 1,
        "flags", "Flags", DATA_FORMAT, "%07b", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
