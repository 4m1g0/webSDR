"""Sefis M3 / Careud / Sykik SRTP300 TPMS, built around an Infineon SP400 transceiver.

Ported from rtl_433 src/devices/tpms_sefis_m3.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson.

FSK_PCM at 52 us/bit, Manchester (IEEE 802.3) coded, with a long 0xaa preamble and a 16 bit sync word 0x5a9d, followed by a
9 byte payload: B0 B1 B2 B3 B4 B5 B6 CRC:16 (CRC-16 poly 0x1021 init 0x0000 over the preceding 7 bytes).
"""
from ..bit_util import crc16, f32
from ..bitbuffer import BitBuffer
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

SEFIS_M3_SYNC_BITS = 32
SEFIS_M3_PAYLOAD_BYTES = 9  # B0-B6 + CRC:16
SEFIS_M3_PAYLOAD_BITS = SEFIS_M3_PAYLOAD_BYTES * 8
SEFIS_M3_FRAME_BITS = SEFIS_M3_SYNC_BITS + SEFIS_M3_PAYLOAD_BITS * 2

# Raw (pre-Manchester) sync word, decodes to 0x5a9d once XORed with 0xff below.
_SYNC = b"\x66\x99\x96\xa6"
_PAGES = {7: 0, 4: 1, 5: 2, 2: 3}


@device(key="tpms_sefis_m3", name="Sefis M3 / Careud / Sykik SRTP300 TPMS", modulation=FSK_PULSE_PCM, short_width=52,
        long_width=52, reset_limit=5000, fields=["model", "type", "pressure_kPa", "temperature_C", "code", "mic"])
def tpms_sefis_m3_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    # Validate message and reject it as fast as possible: check for the sync word.
    pos = bitbuffer.search(0, 0, _SYNC, SEFIS_M3_SYNC_BITS)
    if pos == bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY  # no sync word detected
    if pos + SEFIS_M3_FRAME_BITS > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_LENGTH

    pos += SEFIS_M3_SYNC_BITS
    packet = BitBuffer()
    bitbuffer.manchester_decode(0, pos, packet, SEFIS_M3_PAYLOAD_BITS)
    if packet.bits_per_row[0] < SEFIS_M3_PAYLOAD_BITS:
        return DECODE_ABORT_LENGTH

    b = [packet.bb[0][i] ^ 0xff for i in range(SEFIS_M3_PAYLOAD_BYTES)]

    crc = crc16(b, 7, 0x1021, 0x0000)
    crc_recv = (b[7] << 8) | b[8]
    if crc != crc_recv:
        decoder.logf(1, "tpms_sefis_m3_decode", "CRC invalid %04x != %04x", crc, crc_recv)
        return DECODE_FAIL_MIC

    pressure_page = _PAGES.get(b[4] >> 5, -1)
    has_pressure = pressure_page >= 0
    pressure_kpa = 0.0
    if has_pressure:
        code = (pressure_page << 13) | ((b[4] & 0x1f) << 8) | b[5]
        pressure_kpa = f32((code - 0x0e00) / f32(102.4))
        if pressure_kpa < 0.0:
            pressure_kpa = 0.0

    temp_code = (b[2] + b[5]) & 0xff
    temperature_c = 14 + (temp_code & 0x0f)

    code_str = "%02x%02x%02x%02x%02x%02x%02x" % (b[0], b[1], b[2], b[3], b[4], b[5], b[6])

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Sefis-M3",
        "type", "", DATA_STRING, "TPMS",
        "pressure_kPa", "Pressure", DATA_COND, has_pressure, DATA_FORMAT, "%.0f kPa", DATA_DOUBLE, pressure_kpa,
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temperature_c),
        "code", "Undecoded data", DATA_STRING, code_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
