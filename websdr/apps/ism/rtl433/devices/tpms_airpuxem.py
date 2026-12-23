"""Airpuxem TPMS TYH11_EU6_ZQ.

Ported from rtl_433 src/devices/tpms_airpuxem.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import crc8, s8
from ..bitbuffer import BitBuffer, bitrow_hex
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, \
    FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


def tpms_airpuxem_decode(decoder, bitbuffer, row, bitpos):
    dec = BitBuffer()

    # Decode up to ~200 bits of Manchester into a temp buffer
    bitbuffer.manchester_decode(row, bitpos, dec, 354)
    if dec.bits_per_row[0] < 84:  # 4 ("FIVE") + 64 (CRC'ed data) + 8 (CRC) + 8 (CRC again) = 84 bits
        return DECODE_FAIL_SANITY

    b = dec.bb[0]

    nbits = dec.bits_per_row[0]

    # Basic structural checks
    if (b[0] >> 4) != 0x5:
        return DECODE_FAIL_SANITY  # header nibble mismatch

    # Compute CRC over 64 bits starting right after the 4-bit constant header (FIVE)
    payload = bytearray(16)
    dec.extract_bytes(0, 4, payload, 64)
    crc_calc = crc8(payload, 8, 0x2f, 0xaa)

    # Extract two CRC bytes following the 4+64-bit payload
    crcs = bytearray(2)
    dec.extract_bytes(0, 4 + 64, crcs, 16)
    if crcs[0] != crc_calc:
        decoder.logf(2, "tpms_airpuxem_decode", "CRC mismatch calc=%02x exp0=%02x exp1=%02x len=%u", crc_calc,
                     crcs[0], crcs[1], nbits)
        return DECODE_FAIL_MIC

    # Extract bitstream starting at bit offset 4
    id_bytes = bytearray(10)
    dec.extract_bytes(0, 4, id_bytes, 10 * 8)
    id_ = (id_bytes[0] << 24) | (id_bytes[1] << 16) | (id_bytes[2] << 8) | id_bytes[3]

    id_str = "%08x" % id_

    flags = (id_bytes[4] >> 4) & 0x07
    position = id_bytes[4] & 0x07
    pressure = (id_bytes[5] | (((id_bytes[4] >> 7) & 1) << 8) | (((id_bytes[4] >> 3) & 1) << 9)) - 100
    temperature = s8(id_bytes[6])
    battery = id_bytes[7]

    code_str = bitrow_hex(b, 11 * 8)

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Airpuxem-TYH11EU6ZQ",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "position", "", DATA_INT, position,
        "flags", "", DATA_INT, flags,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.0f kPa", DATA_DOUBLE, float(pressure),
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, float(temperature),
        "battery_V", "Battery", DATA_FORMAT, "%.1f V", DATA_DOUBLE, float(battery) * 0.02,
        "code", "", DATA_STRING, code_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_airpuxem", name="Airpuxem TPMS TYH11_EU6_ZQ", modulation=FSK_PULSE_PCM, short_width=52,
        long_width=52, reset_limit=150,
        fields=["model", "type", "id", "position", "flags", "pressure_kPa", "temperature_C", "battery_V", "code",
                "mic"])
def tpms_airpuxem_callback(decoder, bitbuffer):
    # full preamble is (hex) 5555555555555555555555555555555555555555555556
    # invert, search preamble on each row, then decode after it
    preamble_pattern = bytes([0xaa, 0xaa, 0xa9])  # after invert

    ret = 0
    events = 0

    bitbuffer.invert()

    for row in range(bitbuffer.num_rows):
        bitpos = 0
        while True:
            bitpos = bitbuffer.search(row, bitpos, preamble_pattern, 24)
            if bitpos + 80 > bitbuffer.bits_per_row[row]:
                break
            ret = tpms_airpuxem_decode(decoder, bitbuffer, row, bitpos + 24)
            if ret > 0:
                events += ret
            bitpos += 2

    return events if events > 0 else ret
