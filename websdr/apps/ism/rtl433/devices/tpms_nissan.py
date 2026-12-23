"""Nissan FSK 37 bit Manchester encoded checksummed TPMS data.

Ported from rtl_433 src/devices/tpms_nissan.c (GPL-2.0-or-later), Copyright (C) 2021 Alex Wilson <alex.david.wilson@gmail.com>.

Data format:

    MODE:3d TPMS_ID:24h (PSI+THREE)*FOUR=8d UNKNOWN:2b
"""
from ..bit_util import f32
from ..bitbuffer import BitBuffer
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


def tpms_nissan_checksum(b):
    """sum2N checksum, returns 0 for a valid message (see rtl_433 issue #1024)."""
    chk = 0
    for i in range(4):
        chk = (chk + (b[i] >> 7)) & 0xFF
        chk = (chk + (b[i] >> 5)) & 0xFF
        chk = (chk + (b[i] >> 3)) & 0xFF
        chk = (chk + (b[i] >> 1)) & 0xFF
        chk = (chk + ((b[i] << 1) & 0xFF)) & 0xFF
    chk = (chk + (b[4] >> 7)) & 0xFF
    chk = (chk + (b[4] >> 5)) & 0xFF
    chk = (chk + (b[4] >> 3)) & 0xFF
    return ~chk & 0x03


def tpms_nissan_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, packet_bits, 113)

    if packet_bits.bits_per_row[0] < 37:
        return DECODE_FAIL_SANITY

    packet_bits.invert()  # Manchester (G.E. Thomas) Decoded
    b = packet_bits.bb[0]

    if tpms_nissan_checksum(b) != 0:
        return DECODE_FAIL_MIC

    # MODE:3d
    mode = b[0] >> 5
    # TPMS_ID:24h
    id_ = ((b[0] & 0x1F) << 19) | (b[1] << 11) | (b[2] << 3) | (b[3] >> 5)
    # (PSI+THREE)*FOUR=8d
    pressure_raw = ((b[3] & 0x1F) << 3) | (b[4] >> 5)
    pressure_psi = f32(f32(pressure_raw / f32(4.0)) - 3.0)
    # UNKNOWN:2b
    unknown = (b[4] & 0x1F) >> 3

    id_str = "%06x" % id_

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Nissan",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "mode", "", DATA_INT, mode,
        "pressure_PSI", "Pressure", DATA_FORMAT, "%.1f PSI", DATA_DOUBLE, pressure_psi,
        "unknown", "", DATA_INT, unknown,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


@device(key="tpms_nissan", name="Nissan TPMS", modulation=FSK_PULSE_PCM, short_width=120, long_width=120,
        reset_limit=250, disabled=0, fields=["model", "type", "id", "mode", "pressure_PSI", "unknown", "mic"])
def tpms_nissan_callback(decoder, bitbuffer):
    # preamble is f5 55 55 55 e
    preamble_pattern = b"\xf5\x55\x55\x55\xe0"  # 36 bits

    ret = 0
    events = 0

    # Find a preamble with enough bits after it that it could be a complete packet
    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 36)
        if bitpos + 77 > bitbuffer.bits_per_row[0]:
            break
        ret = tpms_nissan_decode(decoder, bitbuffer, 0, bitpos + 36)
        if ret > 0:
            events += ret
        bitpos += 1

    return events if events > 0 else ret
