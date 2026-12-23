"""ELV Energy Counter ESA 1000/2000, GIRA EHZ.

Ported from rtl_433 src/devices/esa.c (GPL-2.0-or-later), Copyright (C) 2016 TylerDurden23, initial cleanup by
Benjamin Larsson. Bug fixes / modifications for GIRA WST: D. Clawin (DCTRONIC Engineering).

ELV-ESA devices and Gira-EHZ share modulation and decryption. Only the CRC base is different.
"""
import math

from ..bit_util import f32
from ..constants import (DATA_DOUBLE, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device

MAXMSG = 40  # ESA messages


def decrypt_esa(b, blen):
    pos = 0
    salt = 0x89
    crc = 0

    for _ in range(blen - 3):
        byte = b[pos]
        crc = (crc + byte) & 0xFFFF
        b[pos] ^= salt
        pos += 1
        salt = (byte + 0x24) & 0xFF
    crc = (crc + b[pos]) & 0xFFFF
    b[pos] ^= 0xff
    pos += 1
    crc = (((b[blen - 2] << 8) | b[blen - 1]) - crc) & 0xFFFF
    return crc


def _fdiv(a, b):
    """``1.0f * a / b`` in C float arithmetic (division by zero gives inf / nan like IEEE)."""
    a = f32(float(a))
    b = f32(float(b))
    if b == 0.0:
        return math.nan if a == 0.0 else math.copysign(math.inf, a)
    return f32(a / b)


@device(key="esa_energy", name="ESA1000 / ESA2000 Energy Monitor, GIRA Wetterstation",
        modulation=OOK_PULSE_MANCHESTER_ZEROBIT, short_width=260, long_width=0, reset_limit=3000, disabled=1,
        fields=["model", "id", "impulses", "impulses_total", "impulse_constant", "total_kWh", "impulse_kWh",
                "sequence_id", "is_retry", "status", "power", "mic"])
def esa_cost_callback(decoder, bitbuffer):
    b = bytearray(MAXMSG)

    length = bitbuffer.bits_per_row[0]

    if not (length == 176 or length == 160) or bitbuffer.num_rows != 1:
        return DECODE_ABORT_LENGTH

    # remove first two bytes
    bitbuffer.extract_bytes(0, 16, b, length - 16)

    crc = decrypt_esa(b, length // 8 - 2)

    if crc == 0xf00f:
        is_retry = b[0] >> 7
        sequence_id = b[0] & 0x7f
        deviceid = (b[1] << 8) | b[2]
        impulses_val = (b[9] << 8) | b[10]
        impulses_total = (b[5] << 24) | (b[6] << 16) | (b[7] << 8) | b[8]
        impulse_constant = ((b[14] << 8) | b[15]) ^ b[1]
        energy_total_val = _fdiv(impulses_total, impulse_constant)
        energy_impulse_val = _fdiv(impulses_val, impulse_constant)

        if b[3] == 0x01:
            model = "ESAx000WZ"
        elif b[3] == 0x03:
            model = "ESA1000Z"
        else:
            model = "ESA-unknown"
        data = data_make(
            "model", "Model", DATA_STRING, model,
            "id", "Id", DATA_INT, deviceid,
            "impulses", "Impulses", DATA_INT, impulses_val,
            "impulses_total", "Impulses Total", DATA_INT, impulses_total,
            "impulse_constant", "Impulse Constant", DATA_INT, impulse_constant,
            "total_kWh", "Energy Total", DATA_DOUBLE, energy_total_val,
            "impulse_kWh", "Energy Impulse", DATA_DOUBLE, energy_impulse_val,
            "sequence_id", "Sequence ID", DATA_INT, sequence_id,
            "is_retry", "Is Retry", DATA_INT, is_retry,
            "mic", "Integrity", DATA_STRING, "CRC")
    elif crc == 0xee11:
        is_retry = (b[0] >> 6) & 0x01
        sequence_id = b[0] & 0x3f
        deviceid = (b[1] << 8) | b[2]
        status = (b[3] << 8) | b[4]
        impulses_val = (b[11] << 8) | b[12]
        impulses_total = (b[8] << 16) | (b[9] << 8) | b[10]
        impulse_constant = (b[16] << 8) | (b[17] ^ b[1])
        energy_total_val = _fdiv(impulses_total, impulse_constant)
        energy_impulse_val = _fdiv(impulses_val, impulse_constant)
        power = (b[6] << 8) | b[7]

        data = data_make(
            "model", "Model", DATA_STRING, "Gira-EHZ",
            "id", "Id", DATA_INT, deviceid,
            "impulses", "Impulses", DATA_INT, impulses_val,
            "impulses_total", "Impulses Total", DATA_INT, impulses_total,
            "impulse_constant", "Impulse Constant", DATA_INT, impulse_constant,
            "total_kWh", "Energy Total", DATA_DOUBLE, energy_total_val,
            "impulse_kWh", "Energy Impulse", DATA_DOUBLE, energy_impulse_val,
            "sequence_id", "Sequence ID", DATA_INT, sequence_id,
            "is_retry", "Is Retry", DATA_INT, is_retry,
            "status", "Status/Type", DATA_INT, status,
            "power", "Power", DATA_INT, power,
            "mic", "Integrity", DATA_STRING, "CRC")
    else:
        decoder.logf(1, "esa_cost_callback", "Bad CRC: %04x", crc)
        return DECODE_FAIL_MIC

    decoder.output_data(data)
    return 1
