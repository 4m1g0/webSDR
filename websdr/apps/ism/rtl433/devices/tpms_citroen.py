"""Citroen FSK 10 byte Manchester encoded checksummed TPMS data (also Peugeot and likely Fiat, Mitsubishi, VDO-types).

Ported from rtl_433 src/devices/tpms_citroen.c (GPL-2.0-or-later), Copyright (C) 2017 Christian W. Zuckschwerdt <zany@triq.net>.

Packet nibbles:

    UU  IIIIIIII FR  PP TT BB  CC

- U = state, decoding unknown, not included in checksum
- I = id
- F = flags
- R = repeat counter (seen: 0,1,2,3)
- P = Pressure (kPa in 1.364 steps, about fifth PSI?)
- T = Temperature (deg C offset by 50)
- B = Battery?
- C = Checksum, XOR bytes 1 to 9 = 0
"""
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def tpms_citroen_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, packet_bits, 88)

    if packet_bits.bits_per_row[0] < 80:
        return DECODE_FAIL_SANITY  # sanity check failed

    b = packet_bits.bb[0]

    if b[6] == 0 or b[7] == 0:
        return DECODE_ABORT_EARLY  # sanity check failed

    crc = b[1] ^ b[2] ^ b[3] ^ b[4] ^ b[5] ^ b[6] ^ b[7] ^ b[8] ^ b[9]
    if crc != 0:
        return DECODE_FAIL_MIC  # bad checksum

    state = b[0]  # not covered by CRC
    id_ = (b[1] << 24 | b[2] << 16 | b[3] << 8 | b[4]) & 0xFFFFFFFF
    flags = b[5] >> 4
    repeat = b[5] & 0x0f
    pressure = b[6]
    temperature = b[7]
    maybe_battery = b[8]

    state_str = "%02x" % state
    id_str = "%08x" % id_

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Citroen",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "state", "", DATA_STRING, state_str,
        "flags", "", DATA_INT, flags,
        "repeat", "", DATA_INT, repeat,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.0f kPa", DATA_DOUBLE, pressure * 1.364,
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, temperature - 50.0,
        "maybe_battery", "", DATA_INT, maybe_battery,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


@device(key="tpms_citroen", name="Citroen TPMS", modulation=FSK_PULSE_PCM, short_width=52, long_width=52,
        reset_limit=150,
        fields=["model", "type", "id", "state", "flags", "repeat", "pressure_kPa", "temperature_C", "maybe_battery",
                "code", "mic"])
def tpms_citroen_callback(decoder, bitbuffer):
    # full preamble is 55 55 55 56 (inverted: aa aa aa a9)
    preamble_pattern = b"\xaa\xa9"  # 16 bits
    # full trailer is 01111110

    ret = 0
    events = 0

    bitbuffer.invert()

    # Find a preamble with enough bits after it that it could be a complete packet
    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 16)
        if bitpos + 178 > bitbuffer.bits_per_row[0]:
            break
        ret = tpms_citroen_decode(decoder, bitbuffer, 0, bitpos + 16)
        if ret > 0:
            events += ret
        bitpos += 2

    return events if events > 0 else ret
