"""Efergy IR Optical energy consumption meter.

Ported from rtl_433 src/devices/efergy_optical.c (GPL-2.0-or-later), Copyright (C) 2016 Adrian Stevenson.

12 bytes: static id, interval flag (red/orange/green led = 30/60/90 s), pulse count, sample frequency, CRC16 (xmodem).
"""
from ..bit_util import crc16, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="efergy_optical", name="Efergy Optical", modulation=FSK_PULSE_PWM, short_width=64, long_width=136,
        sync_width=500, reset_limit=400, fields=["model", "id", "pulses", "pulsecount", "energy_kWh", "mic"])
def efergy_optical_callback(decoder, bitbuffer):
    num_bits = bitbuffer.bits_per_row[0]
    bytes_ = bitbuffer.bb[0]

    if num_bits < 96 or num_bits > 100:
        return DECODE_ABORT_LENGTH

    # The bit buffer isn't always aligned to the transmitted data, so search for data start and shift out the bits
    # which aren't part of the data. The data always starts with 0000 (or 1111 if gaps/pulses are mixed up).
    while (bytes_[0] & 0xf0) != 0xf0 and (bytes_[0] & 0xf0) != 0x00:
        num_bits -= 1
        if num_bits < 96:
            return DECODE_ABORT_EARLY
        for i in range((num_bits + 7) // 8):
            bytes_[i] = (bytes_[i] << 1) & 0xFF
            bytes_[i] |= (bytes_[i + 1] & 0x80) >> 7

    # Sometimes pulses and gaps are mixed up. If this happens, invert all bytes to get correct interpretation.
    if bytes_[0] & 0xf0:
        for i in range(12):
            bytes_[i] = ~bytes_[i] & 0xFF

    # reject false positives
    if bytes_[8] == 0 and bytes_[9] == 0 and bytes_[10] == 0 and bytes_[11] == 0:
        return DECODE_FAIL_SANITY

    # Calculate checksum for bytes[0..9]: crc16 xmodem (init 0x0000, poly 0x1021)
    csum1 = (bytes_[10] << 8) | bytes_[11]
    crc = crc16(bytes_, 10, 0x1021, 0x0000)
    if crc != csum1:
        decoder.log(1, "efergy_optical_callback", "CRC error.")
        return DECODE_FAIL_MIC

    id_ = (bytes_[0] << 16) | (bytes_[1] << 8) | bytes_[2]

    # interval: red led (every 30s): bytes[3]=64, orange led (every 60s): 80, green led (every 90s): 96
    seconds = f32((((bytes_[3] & 0x30) >> 4) + 1) * f32(30.0))
    pulsecount = bytes_[8]

    # this setting depends on your electricity meter's optical output
    for imp_kwh in (4000, 3200, 2000, 1000, 500):
        energy = f32(f32(pulsecount / imp_kwh) * f32(3600 / seconds))
        data = data_make(
            "model", "Model", DATA_STRING, "Efergy-Optical",
            "id", "", DATA_INT, id_,
            "pulses", "Pulse-rate", DATA_INT, imp_kwh,
            "pulsecount", "Pulse-count", DATA_INT, pulsecount,
            "energy_kWh", "Energy", DATA_FORMAT, "%.3f kWh", DATA_DOUBLE, energy,
            "mic", "Integrity", DATA_STRING, "CRC",
            None)
        decoder.output_data(data)
    return 1
