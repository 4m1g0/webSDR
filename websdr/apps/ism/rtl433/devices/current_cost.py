"""CurrentCost TX, CurrentCost EnviR current sensors.

Ported from rtl_433 src/devices/current_cost.c (GPL-2.0-or-later), Copyright (C) 2015 Emmanuel Navarro,
CurrentCost EnviR added by Neil Cowburn.
"""
from ..bitbuffer import BitBuffer
from ..constants import DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


@device(key="current_cost", name="CurrentCost Current Sensor", modulation=FSK_PULSE_PCM, short_width=250,
        long_width=250, reset_limit=8000,
        fields=["model", "id", "subtype", "power0_W", "power1_W", "power2_W", "power0"])
def current_cost_decode(decoder, bitbuffer):
    packet = BitBuffer()
    is_envir = 0

    bitbuffer.invert()

    init_pattern_classic = bytes([0xcc, 0xcc, 0xcc, 0xce, 0x91, 0x5d])  # 45 bits (! last 3 bits is not init)
    # The EnviR transmits 0x55 0x55 0x55 0x55 0x2D 0xD4: a 4-byte preamble and a 2-byte syncword.
    # The init pattern is inverted and left-shifted by 1 bit so that the decoder starts with a high bit.
    init_pattern_envir = bytes([0x55, 0x55, 0x55, 0x55, 0xa4, 0x57])

    start_pos = bitbuffer.search(0, 0, init_pattern_envir, 48)
    if start_pos + 47 + 112 <= bitbuffer.bits_per_row[0]:
        is_envir = 1
        # the 47th bit is always 0 (last bit of the 0x2DD4 syncword), adjust the offset by 1
        start_pos += 47
    else:
        start_pos = bitbuffer.search(0, 0, init_pattern_classic, 45)
        if start_pos + 45 + 112 > bitbuffer.bits_per_row[0]:
            return DECODE_ABORT_EARLY
        start_pos += 45

    bitbuffer.manchester_decode(0, start_pos, packet, 0)
    if packet.bits_per_row[0] < 64:
        return DECODE_ABORT_EARLY

    b = packet.bb[0]

    # Meter (b[0] = 0000xxxx) bits 5 and 4 are "unknown", but always 0 to date.
    if (b[0] & 0xf0) == 0:
        device_id = (b[0] & 0x0f) << 8 | b[1]
        watt0 = 0
        watt1 = 0
        watt2 = 0
        # Check the "Data valid indicator" bit is 1 before using the sensor values
        if (b[2] & 0x80) == 128:
            watt0 = (b[2] & 0x7F) << 8 | b[3]
        if (b[4] & 0x80) == 128:
            watt1 = (b[4] & 0x7F) << 8 | b[5]
        if (b[6] & 0x80) == 128:
            watt2 = (b[6] & 0x7F) << 8 | b[7]

        data = data_make(
            "model", "", DATA_COND, is_envir, DATA_STRING, "CurrentCost-EnviR",
            "model", "", DATA_COND, not is_envir, DATA_STRING, "CurrentCost-TX",
            "id", "Device Id", DATA_FORMAT, "%d", DATA_INT, device_id,
            "power0_W", "Power 0", DATA_FORMAT, "%d W", DATA_INT, watt0,
            "power1_W", "Power 1", DATA_FORMAT, "%d W", DATA_INT, watt1,
            "power2_W", "Power 2", DATA_FORMAT, "%d W", DATA_INT, watt2,
            None)
        decoder.output_data(data)
        return 1

    # Counter (b[0] = 0100xxxx) bits 5 and 4 are "unknown", but always 0 to date.
    elif (b[0] & 0xf0) == 64:
        device_id = (b[0] & 0x0f) << 8 | b[1]
        # b[2] is "Apparently unused"
        sensor_type = b[3]  # Sensor type. Valid values are: 2-Electric, 3-Gas, 4-Water
        c_impulse = b[4] << 24 | b[5] << 16 | b[6] << 8 | b[7]

        data = data_make(
            "model", "", DATA_COND, is_envir, DATA_STRING, "CurrentCost-EnviRCounter",
            "model", "", DATA_COND, not is_envir, DATA_STRING, "CurrentCost-Counter",
            "subtype", "Sensor Id", DATA_FORMAT, "%d", DATA_INT, sensor_type,
            "id", "Device Id", DATA_FORMAT, "%d", DATA_INT, device_id,
            "power0", "Counter", DATA_FORMAT, "%d", DATA_INT, c_impulse,
            None)
        decoder.output_data(data)
        return 1

    return 0
