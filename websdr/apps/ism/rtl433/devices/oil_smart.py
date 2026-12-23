"""Oil tank monitor using manchester encoded FSK protocol with CRC.

Ported from rtl_433 src/devices/oil_smart.c (GPL-2.0-or-later), Copyright (C) 2022 Christian W. Zuckschwerdt
<zany@triq.net>. Device analysis by StarMonkey1, improved device mapping by havochome.

Tested with the Apollo Ultrasonic Smart liquid monitor (FSK, 433.92M). Preamble plus de-sync of 555558, followed by a
Manchester-coded 64-bit payload: ID:32h flags, counter, depth (cm) and CRC-8 (poly 0x31, reflected).
"""
from ..bit_util import crc8le
from ..bitbuffer import BitBuffer
from ..constants import DATA_FORMAT, DATA_INT, DATA_STRING, FSK_PULSE_PCM
from ..output import data_make
from ..registry import device


def oil_smart_decode(decoder, bitbuffer, row, bitpos):
    databits = BitBuffer()
    bitbuffer.manchester_decode(row, bitpos, databits, 64)

    if databits.bits_per_row[0] < 64:
        return 0  # DECODE_ABORT_LENGTH

    b = databits.bb[0]

    if crc8le(b, 8, 0x31, 0x00):
        decoder.log(2, "oil_smart_decode", "CRC8 fail")
        return 0  # DECODE_FAIL_MIC

    # 32 bit sensor ID is stable
    unit_id = (b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]

    # TxStatus - 0 normal 30/33 mins repeat tx, 1 rapid 0.5/1 second repeat; B4 bit 7 (0x40)
    txstatus = "Rapid" if (b[4] & 0x40) else "Normal"

    # temp_ok - warm enough to work 1 - too cold 0
    temp_ok = 1  # temp ok by default
    if (b[4] & 0x10) == (b[4] & 0x20):
        temp_ok = 0

    # battery level OK - 1 OK - 0 low?; B4 bit 3 (0x04)
    battery = (b[4] & 0x04) >> 2

    sensor = b[4] & 0x03
    counter = (b[5] & 0xf0) >> 4
    unknown = (b[5] & 0x0d) >> 1

    # depth in cm msb B5 bit 1 (0x01) and B6; zero depth is a bad reading
    depth = ((b[5] & 0x01) << 8) + b[6]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Oil-Ultrasonic",
        "id", "", DATA_FORMAT, "%08x", DATA_INT, unit_id,
        "depth_cm", "Depth", DATA_INT, depth,
        "txstatus", "TxStatus", DATA_STRING, txstatus,
        "temp_ok", "temp_ok", DATA_INT, temp_ok,
        "battery_ok", "Battery", DATA_INT, battery,
        "sensor", "Sensor?", DATA_INT, sensor,
        "counter", "Counter", DATA_INT, counter,
        "unknown", "unknown", DATA_INT, unknown,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="oil_smart", name="Oil Ultrasonic SMART FSK", modulation=FSK_PULSE_PCM, short_width=500, long_width=500,
        gap_limit=2000, reset_limit=9000,
        fields=["model", "id", "depth_cm", "txstatus", "temp_ok", "battery_ok", "sensor", "counter", "unknown", "mic"])
def oil_smart_callback(decoder, bitbuffer):
    preamble_pattern = bytes([0x55, 0x58])
    # End of frame is the last half-bit repeated additional 2 times, then 4 times mark.

    bitpos = 0
    events = 0

    # Find a preamble with enough bits after it that it could be a complete packet
    while True:
        bitpos = bitbuffer.search(0, bitpos, preamble_pattern, 16)
        if bitpos + 128 > bitbuffer.bits_per_row[0]:
            break
        events += oil_smart_decode(decoder, bitbuffer, 0, bitpos + 16)
        bitpos += 2

    return events
