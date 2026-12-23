"""Geevon TX16-3 Remote Outdoor Sensor with LCD Display.

Ported from rtl_433 src/devices/geevon.c (GPL-2.0-or-later), Contributed by Matt Falcon <falcon4@gmail.com>.

Geevon TX16-3 and TX19-1 are identical except for the checksum (CRC-8 poly 0x31 init 0x7b here).
Data layout: IIIIIIII BxCCxxxx TTTTTTTT TTTT0000 HHHHHHHH FFFFFFFF FFFFFFFF FFFFFFFF CCCCCCCC
(fixed bytes 0xAA 0x55 0xAA, temperature = degrees C * 10 + 500).
"""
from ..bit_util import crc8, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="geevon_tx16", name="Geevon TX16-3 outdoor sensor", modulation=OOK_PULSE_PWM, short_width=250,
        long_width=500, sync_width=750, gap_limit=625, reset_limit=1700,
        fields=["model", "id", "battery_ok", "channel", "temperature_C", "humidity", "mic"])
def geevon_tx16_decode(decoder, bitbuffer):
    # invert all the bits
    bitbuffer.invert()

    # find the most common row, nominal we expect 5 packets
    r = bitbuffer.find_repeated_prefix(5 if bitbuffer.num_rows > 5 else 3, 72)
    if r < 0:
        return DECODE_ABORT_LENGTH

    # work with the best/most repeated capture
    b = bitbuffer.bb[r]

    # Check if the packet has the correct number of bits
    if bitbuffer.bits_per_row[r] != 73:
        decoder.log(1, "geevon_tx16_decode", "Bit length did NOT match.")
        return DECODE_ABORT_LENGTH

    # Check if the fixed bytes are correct
    if b[5] != 0xAA or b[6] != 0x55 or b[7] != 0xAA:
        decoder.log(1, "geevon_tx16_decode", "Fixed bytes did NOT match.")
        return DECODE_FAIL_MIC

    # Verify CRC checksum
    chk = crc8(b, 9, 0x31, 0x7b)
    if chk:
        decoder.log(1, "geevon_tx16_decode", "Checksum did NOT match.")
        return DECODE_FAIL_MIC

    # Extract the data from the packet
    battery_low = b[1] >> 7                      # 0x00: battery good, 0x80: battery low
    channel = ((b[1] & 0x30) >> 4) + 1           # channel: 1, 2, 3
    temp_raw = (b[2] << 4) | (b[3] >> 4)
    temp_c = f32((temp_raw - 500) * f32(0.1))    # temperature is ((degrees c + 500) * 10)
    humidity = b[4]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Geevon-TX163",
        "id", "", DATA_INT, b[0],
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "channel", "Channel", DATA_INT, channel,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
