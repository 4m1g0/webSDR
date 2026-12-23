"""Oil tank monitor using Si4320 framed FSK protocol.

Ported from rtl_433 src/devices/oil_watchman.c (GPL-2.0-or-later), Copyright (C) 2015 David Woodhouse.

Tested devices: Sensor Systems Watchman Sonic, Kingspan Watchman Sonic Plus. Preamble 111000xx, Manchester coded 64 bit
payload with CRC-8 (poly 0x31, reflected), postamble 00xxxxxx or 11xxxxxx.
"""
from ..bit_util import crc8le
from ..bitbuffer import BitBuffer
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


@device(key="oil_watchman", name="Watchman Sonic / Apollo Ultrasonic / Beckett Rocket oil tank monitor",
        modulation=FSK_PULSE_PCM, short_width=1000, long_width=1000,  # NRZ
        reset_limit=4000,
        fields=["model", "id", "flags", "maybetemp", "temperature_C", "binding_countdown", "depth_cm"])
def oil_watchman_decode(decoder, bitbuffer):
    # Start of frame preamble is 111000xx
    preamble_pattern = bytes([0xe0])

    # End of frame is 00xxxxxx or 11xxxxxx depending on final data bit
    postamble_pattern = bytes([0x00, 0xc0])

    bitpos = 0
    events = 0

    # Find a preamble with enough bits after it that it could be a complete packet
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 6)
        if bitpos + 136 > bitbuffer.bits_per_row[0]:
            break

        # Skip the matched preamble bits to point to the data
        bitpos += 6

        databits = BitBuffer()
        bitpos = bitbuffer.manchester_decode(0, bitpos, databits, 64)
        if databits.bits_per_row[0] != 64:
            continue  # DECODE_ABORT_LENGTH

        b = databits.bb[0]

        # Check for postamble, depending on last data bit
        if bitbuffer.search(0, bitpos, postamble_pattern[b[7] & 1:], 2) != bitpos:
            continue  # DECODE_ABORT_EARLY

        if b[7] != crc8le(b, 7, 0x31, 0):
            continue  # DECODE_FAIL_MIC

        # The unit ID changes when you rebind by holding a magnet to the sensor for long enough.
        unit_id = (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]

        # 0x01: Rebinding (magnet held to sensor), 0x08: Leak/theft alarm
        flags = b[4]

        # Not entirely sure what this is but it might be inversely proportional to temperature.
        maybetemp = b[5] >> 2
        temperature = (145.0 - 5.0 * maybetemp) / 3.0

        depth = 0
        binding_countdown = 0
        if flags & 1:
            # When binding, the countdown counts up from 0x51 to 0x5a before the device ID changes.
            binding_countdown = b[6]
        else:
            # A depth reading of zero indicates no reading.
            depth = ((b[5] & 3) << 8) | b[6]

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Oil-SonicSmart",
            "id", "", DATA_FORMAT, "%06x", DATA_INT, unit_id,
            "flags", "", DATA_FORMAT, "%02x", DATA_INT, flags,
            "maybetemp", "", DATA_INT, maybetemp,
            "temperature_C", "", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
            "binding_countdown", "", DATA_INT, binding_countdown,
            "depth_cm", "", DATA_INT, depth))
        events += 1
    return events
