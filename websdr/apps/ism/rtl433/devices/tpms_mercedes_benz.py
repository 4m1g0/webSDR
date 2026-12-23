"""Mercedes Benz Sprinter 4500 TPMS sensor.

Ported from rtl_433 src/devices/tpms_mercedes_benz.c (GPL-2.0-or-later), Copyright (C) 2026 Bruno OCTAU (ProfBoc75).

FSK Manchester zero-bit; preamble 0x002 (12 bits) followed by 10 bytes with CRC-8 (poly 0x2f, init 0xaa).
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device


@device(key="tpms_mercedes_benz", name="Mercedes Benz Sprinter 4500 TPMS sensor",
        modulation=FSK_PULSE_MANCHESTER_ZEROBIT, short_width=25, long_width=25, reset_limit=2000,
        fields=["model", "type", "id", "pressure_PSI", "temperature_C", "counter", "flags1", "flags2", "mic"])
def tpms_mercedes_benz_decode(decoder, bitbuffer):
    preamble = b"\x00\x20"  # 12 bit , 0x002
    b = bytearray(10)

    if bitbuffer.num_rows != 1:
        decoder.logf(2, "tpms_mercedes_benz_decode", "row error")
        return DECODE_ABORT_EARLY

    pos = bitbuffer.search(0, 0, preamble, 12)
    if pos >= bitbuffer.bits_per_row[0]:
        decoder.logf(2, "tpms_mercedes_benz_decode", "Preamble 0x002 not found")
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[0] < 80:
        decoder.logf(1, "tpms_mercedes_benz_decode", "Too short")
        return DECODE_ABORT_LENGTH

    pos += 12
    bitbuffer.extract_bytes(0, pos, b, 80)
    decoder.log_bitrow(2, "tpms_mercedes_benz_decode", b, 80, "MSG")

    if crc8(b, 10, 0x2f, 0xaa):
        decoder.logf(1, "tpms_mercedes_benz_decode", "crc error, expected %02x, calculated %02x", b[9],
                     crc8(b, 9, 0x2f, 0xaa))
        return DECODE_FAIL_MIC  # crc mismatch

    if b[0] != 0x83 and b[0] != 0xa3:
        decoder.logf(1, "tpms_mercedes_benz_decode", "unexpected family/state byte %02x", b[0])
        return DECODE_FAIL_SANITY

    id_str = "%02x%02x%02x%02x" % (b[1], b[2], b[3], b[4])
    pressure_psi = f32(b[5] / f32(2.75))
    temperature_c = b[6] - 51
    counter = b[7] & 0x1f
    flags1 = b[7] >> 5
    flags2 = b[8]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "MercedesBenz-Sprinter",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "pressure_PSI", "Pressure", DATA_FORMAT, "%.1f PSI", DATA_DOUBLE, pressure_psi,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, float(temperature_c),
        "counter", "Counter", DATA_INT, counter,
        "flags1", "Flags 1", DATA_FORMAT, "0b%03b", DATA_INT, flags1,
        "flags2", "Flags 2", DATA_INT, flags2,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
