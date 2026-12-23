"""PMV-107J (Toyota) TPMS.

Ported from rtl_433 src/devices/tpms_pmv107j.c (GPL-2.0-or-later), Copyright (C) 2017 Christian W. Zuckschwerdt <zany@triq.net>.

FSK, differential Manchester, 67 bits after a 7 bit preamble (11111 10), CRC-8 poly 0x13.
"""
from ..bit_util import crc8, f32
from ..bitbuffer import BitBuffer
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


def tpms_pmv107j_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    b = bytearray(9)

    start_pos = bitbuffer.differential_manchester_decode(row, bitpos, packet_bits, 70)  # 67 bits expected
    if start_pos - bitpos < 67 * 2:
        return 0
    decoder.log_bitbuffer(2, "tpms_pmv107j_decode", packet_bits, "")

    # realign the buffer, prepending 6 bits of 0.
    b[0] = packet_bits.bb[0][0] >> 6
    tmp = bytearray(8)
    packet_bits.extract_bytes(0, 2, tmp, 64)
    b[1:9] = tmp
    decoder.log_bitrow(2, "tpms_pmv107j_decode", b, 72, "Realigned")

    crc = b[8]
    if crc8(b, 8, 0x13, 0x00) != crc:
        return 0

    id_ = (b[0] << 26 | b[1] << 18 | b[2] << 10 | b[3] << 2 | b[4] >> 6) & 0xFFFFFFFF  # realigned bits 6 - 34
    status = b[4] & 0x3f  # status bits and 0 filler
    battery_low = (b[4] & 0x20) >> 5
    counter = (b[4] & 0x18) >> 3
    # unknown bit = (b[4] & 0x4) >> 2
    rapid_change = (b[4] & 0x2) >> 1
    failed = b[4] & 0x01
    pressure1 = b[5]
    pressure2 = b[6] ^ 0xff
    temp = b[7]
    pressure_kpa = f32(f32(pressure1 - f32(40.0)) * f32(2.48))
    temperature_c = f32(temp - f32(40.0))

    if pressure1 != pressure2:
        decoder.logf(1, "tpms_pmv107j_decode", "Toyota TPMS pressure check error: %02x vs %02x", pressure1,
                     pressure2)
        return 0

    id_str = "%08x" % id_

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "PMV-107J",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "status", "", DATA_INT, status,
        "battery_ok", "", DATA_INT, int(not battery_low),
        "counter", "", DATA_INT, counter,
        "rapid_change", "", DATA_INT, rapid_change,
        "failed", "", DATA_STRING, "FAIL" if failed else "OK",
        "pressure_kPa", "", DATA_DOUBLE, pressure_kpa,
        "temperature_C", "", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature_c,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="tpms_pmv107j", name="PMV-107J (Toyota) TPMS", modulation=FSK_PULSE_PCM, short_width=100, long_width=100,
        reset_limit=250,
        fields=["model", "type", "id", "status", "battery_ok", "counter", "rapid_change", "failed", "pressure_kPa",
                "temperature_C", "mic"])
def tpms_pmv107j_callback(decoder, bitbuffer):
    # full preamble is (7 bits) 11111 10
    preamble_pattern = b"\xf8"  # 6 bits

    ret = 0
    events = 0

    # Find a preamble with enough bits after it that it could be a complete packet
    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 6)
        if bitpos + 67 * 2 > bitbuffer.bits_per_row[0]:
            break
        ret = tpms_pmv107j_decode(decoder, bitbuffer, 0, bitpos + 6)
        if ret > 0:
            events += ret
        bitpos += 2

    return events if events > 0 else ret
