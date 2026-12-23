"""Oil tank monitor using manchester encoded FSK/ASK protocol.

Ported from rtl_433 src/devices/oil_standard.c (GPL-2.0-or-later), Copyright (C) 2017 Christian W. Zuckschwerdt
<zany@triq.net>, based on code Copyright (C) 2015 David Woodhouse.

Tested: APOLLO ULTRASONIC STANDARD, Tekelek TEK377E, Beckett Rocket TEK377A (915MHz, ASK).
Format: IIII IIII IIII IIII 0FFF L0OP DDDD DDDD (ID, flags, depth in cm).
"""
from ..bitbuffer import BitBuffer
from ..constants import DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM, OOK_PULSE_PCM
from ..output import data_make
from ..registry import device


def oil_standard_decode(decoder, bitbuffer, row, bitpos):
    # The Smart protocol's 555558 preamble contains a Standard sync at bit 10.
    # Reject clipped Smart packets before the checksumless Standard decoder can accept them.
    smart_preamble = bytes([0x55, 0x55, 0x58])
    if bitpos >= 24 and bitbuffer.search(row, bitpos - 24, smart_preamble, 24) == bitpos - 24:
        return 0

    databits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, databits, 41)

    if databits.bits_per_row[0] < 32 or databits.bits_per_row[0] > 40 or (databits.bb[0][4] & 0xfe) != 0:
        return 0

    b = databits.bb[0]

    # The unit ID changes when you rebind by holding a magnet to the sensor for long enough.
    unit_id = (b[0] << 8) | b[1]

    # 0x01: Rebinding, 0x02: High-bit for depth, 0x08: Leak/theft alarm, others unknown
    flags = b[2] & ~0x0A & 0xFF
    alarm = (b[2] & 0x08) >> 3

    depth = 0
    binding_countdown = 0
    if flags & 1:
        # When binding, the countdown counts up from 0x40 to 0x4a before the device ID changes.
        binding_countdown = b[3]
    else:
        # A depth reading of zero indicates no reading.
        depth = ((b[2] & 0x02) << 7) | b[3]
        # This protocol has no checksum; the depth field tops out around 305: reject implausible values.
        if depth > 305:
            decoder.logf(2, "oil_standard_decode", "implausible depth: %u cm", depth)
            return 0

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Oil-SonicStd",
        "id", "", DATA_FORMAT, "%04x", DATA_INT, unit_id,
        "flags", "", DATA_FORMAT, "%02x", DATA_INT, flags,
        "alarm", "", DATA_INT, alarm,
        "binding_countdown", "", DATA_INT, binding_countdown,
        "depth_cm", "", DATA_INT, depth))
    return 1


@device(key="oil_standard", name="Oil Ultrasonic STANDARD FSK", modulation=FSK_PULSE_PCM, short_width=500,
        long_width=500, reset_limit=2000,
        fields=["model", "id", "flags", "alarm", "binding_countdown", "depth_cm"])
@device(key="oil_standard_ask", name="Oil Ultrasonic STANDARD ASK", modulation=OOK_PULSE_PCM, short_width=500,
        long_width=500, reset_limit=2000,
        fields=["model", "id", "flags", "alarm", "binding_countdown", "depth_cm"])
def oil_standard_callback(decoder, bitbuffer):
    preamble_pattern0 = bytes([0x55, 0x5D])
    preamble_pattern1 = bytes([0x55, 0x62])
    # End of frame is the last half-bit repeated additional 4 times

    events = 0

    # Find a preamble with enough bits after it that it could be a complete packet
    for pattern in (preamble_pattern0, preamble_pattern1):
        bitpos = 0
        while True:
            bitpos = bitbuffer.search(0, bitpos, pattern, 16)
            if bitpos + 78 > bitbuffer.bits_per_row[0]:
                break
            events += oil_standard_decode(decoder, bitbuffer, 0, bitpos + 14)
            bitpos += 2
    return events
