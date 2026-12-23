"""EezTire E618 TPMS and Carchet TPMS (same protocol), also TST-507 TPMS.

Ported from rtl_433 src/devices/tpms_eezrv.c (GPL-2.0-or-later), Copyright (C) 2023 Bruno OCTAU (ProfBoc75), Gliebig, and Karen Suhm.

The device uses OOK (ASK) encoding, Manchester coded; the decoder slices the half-bits as PCM with 50 us width.

Data layout:

    PRE CC IIIIII PP TT FF FF

- PRE : FFFF
- C : 8 bit CheckSum, modulo 256 with overflow flag
- I: 24 bit ID
- P: 8 bit pressure  P * 2.5 = Pressure kPa
- T: 8 bit temperature   T - 50 = Temperature C
- F: 16 bit status flags: 0x8000 = low battery, 0x1000 = quick deflation, 0x3000 = quick inflation
"""
from ..bit_util import add_bytes, f32
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="tpms_eezrv", name="EezTire E618, Carchet TPMS, TST-507 TPMS", modulation=OOK_PULSE_PCM, short_width=50,
        long_width=50, reset_limit=120,
        fields=["model", "type", "id", "battery_ok", "pressure_kPa", "temperature_C", "flags", "fast_leak", "inflate",
                "mic"])
def tpms_eezrv_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    # 2 bytes preamble + 1 byte chk + 7 byte data are 80 Manchester coded bits,
    # i.e. 160 PCM half-bits plus a trailing bit
    if bitbuffer.bits_per_row[0] < 160:
        return DECODE_ABORT_LENGTH
    packet = BitBuffer()
    bitbuffer.manchester_decode(0, 0, packet, 0)
    # The decode stops at the first invalid Manchester symbol, the whole packet
    # must be valid and exactly 80 bits, a longer run is e.g. the preamble burst
    if packet.bits_per_row[0] != 10 * 8:
        decoder.logf(2, "tpms_eezrv_decode", "Manchester length check fail (%u bits)", packet.bits_per_row[0])
        return DECODE_ABORT_LENGTH
    b = bytearray(7)
    cc = bytearray(1)
    packet.extract_bytes(0, 16, cc, 1 * 8)
    packet.extract_bytes(0, 24, b, 7 * 8)

    # Verify checksum
    # If the checksum is greater than 0xFF then the MSB is set.
    computed_checksum = add_bytes(b, 7)
    if computed_checksum > 0xff:
        computed_checksum |= 0x80

    if (computed_checksum & 0xff) != cc[0]:
        decoder.log(2, "tpms_eezrv_decode", "Checksum fail")
        return DECODE_FAIL_MIC

    # Reject iMars T240 frames, see tpms_imars_t240.c.
    m = [0] * 8
    m[0] = ~cc[0] & 0xFF
    for i in range(7):
        m[i + 1] = ~b[i] & 0xFF
    if m[7] == m[0] and (m[0] & 0x0f) == (m[1] & 0x0f):
        decoder.log(2, "tpms_eezrv_decode", "DECODE_FAIL_SANITY iMars T240 frame")
        return DECODE_FAIL_SANITY

    flags1 = b[5]
    flags2 = b[6]

    # Known flags1 bits are 0x80 low battery, 0x20 inflating, 0x10 fast leak and
    # 0x40 observed but unknown, the low nibble is always clear. Known flags2 bits
    # are 0x01 the pressure MSB and 0x20 seen during low battery testing.
    if (flags1 & 0x0f) or (flags2 & 0xde):
        decoder.logf(2, "tpms_eezrv_decode", "DECODE_FAIL_SANITY unknown flags %02x%02x", flags1, flags2)
        return DECODE_FAIL_SANITY

    temperature_c = b[4] - 50
    fast_leak_detected = flags1 & 0x10  # fast leak - reports every second
    infl_detected = (flags1 & 0x20) >> 5  # inflating - reports every 15 - 20 sec

    fast_leak = int(bool(fast_leak_detected and not infl_detected))
    pressure_kpa = f32((((flags2 & 0x01) << 8) + b[3]) * f32(2.5))

    low_batt = flags1 >> 7  # Low batt flag is MSB

    id_str = "%02x%02x%02x" % (b[0], b[1], b[2])
    flags_str = "%02x%02x" % (flags1, flags2)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "EezTire-E618",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "battery_ok", "Battery_OK", DATA_INT, int(not low_batt),
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.0f kPa", DATA_DOUBLE, pressure_kpa,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, float(temperature_c),
        "flags", "Flags", DATA_STRING, flags_str,
        "fast_leak", "Fast Leak", DATA_INT, fast_leak,
        "inflate", "Inflate", DATA_INT, infl_detected,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
