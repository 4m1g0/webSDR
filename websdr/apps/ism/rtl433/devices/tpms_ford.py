"""FSK 8 byte Manchester encoded TPMS with simple checksum (Ford Fiesta, Focus, Kuga, Escape, Transit...).

Ported from rtl_433 src/devices/tpms_ford.c (GPL-2.0-or-later), Copyright (C) 2017 Christian W. Zuckschwerdt <zany@triq.net>.

Packet nibbles:

    II II II II PP TT FF CC

- I = ID
- P = Pressure, as PSI * 4
- T = Temperature, as C + 56 (unless 0x80 is on)
- F = Flags
- C = Checksum, SUM bytes 0 to 6 = byte 7
"""
from ..bit_util import f32
from ..bitbuffer import BitBuffer
from ..constants import DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


def tpms_ford_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, packet_bits, 160)

    # require 64 data bits
    if packet_bits.bits_per_row[0] < 64:
        return 0
    b = packet_bits.bb[0]

    if ((b[0] + b[1] + b[2] + b[3] + b[4] + b[5] + b[6]) & 0xff) != b[7]:
        return 0

    id_ = (b[0] << 24 | b[1] << 16 | b[2] << 8 | b[3]) & 0xFFFFFFFF

    # Extract and log code to aid in debugging.
    code = b[4] << 16 | b[5] << 8 | b[6]

    # The bit at byte6-0x20 is shifted to 0x100.
    psibits = ((b[6] & 0x20) << 3) | b[4]
    pressure_psi = f32(psibits * f32(0.25))

    temperature_valid = 0
    temperature_c = -1000

    if (b[5] & 0x80) == 0:
        temperature_valid = 1
        temperature_c = (b[5] & 0x7f) - 56

    learn = 0
    moving = 0
    unknown = 0
    sel = b[6] & 0x4c
    if sel == 0x8:
        # In response to learn tool
        learn = 1
    elif sel == 0x4:
        # At rest.
        pass
    elif sel == 0x44:
        # Moving.
        moving = 1
    else:
        # These three bits taken together do not match a known pattern.
        unknown = b[6] & 0x4c

    # 0x80 and 0x10 are expected to be 0.
    unknown |= b[6] & 0x90

    # Reject the combinations the decoder itself doesn't recognize.
    if unknown != 0:
        decoder.logf(2, "tpms_ford_decode", "unexpected flag bits: %02x", unknown)
        return 0

    # Low-order 2 bits are variously 01, 10.
    unknown_3 = b[6] & 0x3

    id_str = "%08x" % id_
    code_str = "%06x" % code
    unknown_str = "%02x" % unknown
    unknown_3_str = "%01x" % unknown_3

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Ford",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "pressure_PSI", "Pressure", DATA_FORMAT, "%.2f PSI", DATA_DOUBLE, pressure_psi,
        "temperature_C", "Temperature", DATA_COND, temperature_valid, DATA_FORMAT, "%.1f C", DATA_DOUBLE,
        f32(temperature_c),
        "moving", "Moving", DATA_INT, moving,
        "learn", "Learn", DATA_INT, learn,
        "code", "", DATA_STRING, code_str,
        "unknown", "", DATA_STRING, unknown_str,
        "unknown_3", "", DATA_STRING, unknown_3_str,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


@device(key="tpms_ford", name="Ford TPMS", modulation=FSK_PULSE_PCM, short_width=52, long_width=52, reset_limit=150,
        fields=["model", "type", "id", "flags", "pressure_PSI", "temperature_C", "moving", "learn", "code", "unknown",
                "unknown_3", "mic"])
def tpms_ford_callback(decoder, bitbuffer):
    # full preamble is 55 55 55 56 (inverted: aa aa aa a9)
    preamble_pattern = b"\xaa\xa9"  # 16 bits

    ret = 0
    events = 0

    bitbuffer.invert()

    for row in range(bitbuffer.num_rows):
        bitpos = 0
        # Find a preamble with enough bits after it that it could be a complete packet
        while True:
            bitpos = bitbuffer.search(row, bitpos, preamble_pattern, 16)
            if bitpos + 144 > bitbuffer.bits_per_row[row]:
                break
            ret = tpms_ford_decode(decoder, bitbuffer, row, bitpos + 16)
            if ret > 0:
                events += ret
            bitpos += 15

    return events if events > 0 else ret
