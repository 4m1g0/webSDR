"""Honda (TRW PPA-GF33) TPMS sensor.

Ported from rtl_433 src/devices/tpms_honda.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

FSK, IEEE 802.3 Manchester coded, ~50 us half-bit. Every capture starts with the same 23 raw bits (marker).
Data layout, 8 bytes after the marker:

    PP TT II II II II FF CC

- P: Pressure, raw * 0.2 PSI; T: Temperature, offset by 50 C; I: 32 bit sensor ID; F: Flags;
  C: CRC-8/SMBUS, poly 0x07, init 0x00, over the preceding 7 bytes.
"""
from ..bit_util import crc8, f32
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

_MARKER = b"\xda\xe3\x54"  # 23 bits


@device(key="tpms_honda", name="Honda (TRW PPA-GF33) TPMS", modulation=FSK_PULSE_PCM, short_width=50, long_width=50,
        reset_limit=200, fields=["model", "type", "id", "pressure_PSI", "temperature_C", "flags", "mic"])
def tpms_honda_callback(decoder, bitbuffer):
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    if bitbuffer.search(0, 0, _MARKER, 23) != 0:
        return DECODE_ABORT_EARLY  # marker not found at row start
    bitpos = 23

    # 8 bytes Manchester coded is 128 raw bits; reject a truncated capture
    if bitpos + 128 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH

    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(0, bitpos, packet_bits, 64)
    if packet_bits.bits_per_row[0] < 64:
        return DECODE_ABORT_LENGTH

    b = packet_bits.bb[0]

    if crc8(b, 7, 0x07, 0x00) != b[7]:
        return DECODE_FAIL_MIC

    pressure_raw = b[0]
    pressure_psi = f32(pressure_raw * f32(0.2))
    temperature_raw = b[1]
    temperature_c = temperature_raw - 50
    id_ = ((b[2] << 24) | (b[3] << 16) | (b[4] << 8) | b[5]) & 0xFFFFFFFF
    flags = b[6]

    # Avoid TRW GQ4-44T / Elantra2012 overlap
    if 0 < pressure_raw < 50:
        return DECODE_ABORT_EARLY

    id_str = "%08x" % id_

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Honda-TRW",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "pressure_PSI", "Pressure", DATA_FORMAT, "%.1f PSI", DATA_DOUBLE, pressure_psi,
        "temperature_C", "Temperature", DATA_FORMAT, "%d C", DATA_INT, temperature_c,
        "flags", "Flags", DATA_FORMAT, "%02x", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
