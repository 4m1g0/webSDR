"""Unbranded SolarTPMS for trucks.

Ported from rtl_433 src/devices/tpms_truck.c (GPL-2.0-or-later), Copyright (C) 2021 Christian W. Zuckschwerdt <zany@triq.net>.

FSK Manchester coded, 9 bytes with XOR checksum, preamble 0xaaaaa9 (after invert).
"""
from ..bit_util import f32, xor_bytes
from ..bitbuffer import BitBuffer
from ..constants import DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


def tpms_truck_decode(decoder, bitbuffer, row, bitpos):
    packet_bits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, packet_bits, 76)

    if packet_bits.bits_per_row[row] < 76:
        return 0  # DECODE_FAIL_SANITY

    b = bytearray(9)
    packet_bits.extract_bytes(0, 4, b, 72)

    # reject all-zero data, the XOR checksum can't catch it
    if not b[0] and not b[1] and not b[2] and not b[3]:
        return 0  # DECODE_FAIL_SANITY

    chk = xor_bytes(b, 9)
    if chk != 0:
        return 0  # DECODE_FAIL_MIC

    id_ = ((b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]) & 0xFFFFFFFF
    wheel = b[4]
    flags = b[5] >> 4
    pressure = ((b[5] & 0x0f) << 8) | b[6]
    temperature = b[7]
    pressure_alert = int((flags & 0x4) == 0x4)
    battery_ok = int((flags & 0x3) == 0x3)  # 0x3 = battery ok, 0x0 = battery low, else unknown.

    id_str = "%08x" % id_

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Truck",
        "type", "", DATA_STRING, "TPMS",
        "id", "", DATA_STRING, id_str,
        "wheel", "", DATA_INT, wheel,
        "pressure_kPa", "Pressure", DATA_FORMAT, "%.0f kPa", DATA_DOUBLE, f32(pressure),
        "temperature_C", "Temperature", DATA_FORMAT, "%.0f C", DATA_DOUBLE, f32(temperature),
        "pressure_alert", "Pressure Alert", DATA_COND, pressure_alert, DATA_INT, pressure_alert,
        "battery_ok", "Battery Ok", DATA_INT, battery_ok,
        "flags", "Flag?", DATA_FORMAT, "%x", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


@device(key="tpms_truck", name="Unbranded SolarTPMS for trucks", modulation=FSK_PULSE_PCM, short_width=52,
        long_width=52, reset_limit=150,
        fields=["model", "type", "id", "wheel", "pressure_kPa", "temperature_C", "pressure_alert", "battery_ok",
                "flags", "mic"])
def tpms_truck_callback(decoder, bitbuffer):
    # preamble
    preamble_pattern = b"\xaa\xaa\xa9"  # after invert

    events = 0

    bitbuffer.invert()

    # Find a preamble with enough bits after it that it could be a complete packet
    bitpos = 0
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 24)
        if bitpos + 160 > bitbuffer.bits_per_row[0]:
            break
        events += tpms_truck_decode(decoder, bitbuffer, 0, bitpos + 24)
        bitpos += 2

    return events
