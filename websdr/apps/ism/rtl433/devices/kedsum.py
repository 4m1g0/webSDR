"""Kedsum temperature and humidity sensor, also NC-7415 from Pearl.

Ported from rtl_433 src/devices/kedsum.c (GPL-2.0-or-later), Copyright (C) 2016 John Lifsey, enhanced (C) 2019 Christian W. Zuckschwerdt.

Largely the same as esperanza_ews, s3318p. Frame structure:
    Byte:      0        1        2        3        4
    Nibble:    1   2    3   4    5   6    7   8    9   10
    Type:   00 IIIIIIII BBCC++++ ttttTTTT hhhhHHHH FFFFXXXX
X: CRC-4 poly 0x3 init 0x0 xor last 4 bits
"""
from ..bit_util import crc4, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="kedsum", name="Kedsum Temperature & Humidity Sensor, Pearl NC-7415", modulation=OOK_PULSE_PPM,
        short_width=2000, long_width=4000, gap_limit=4400, reset_limit=9400,
        fields=["model", "id", "channel", "battery_ok", "flags", "temperature_F", "humidity", "mic"])
def kedsum_callback(decoder, bitbuffer):
    b = bytearray(6)
    # the signal should start with 15 sync pulses (empty rows), require at least 5 received syncs
    if (bitbuffer.num_rows < 5 or any(bitbuffer.bits_per_row[i] != 0 for i in range(5))):
        return DECODE_ABORT_EARLY
    # the signal should have 6 repeats with a sync pulse between, require at least 4 received repeats
    r = bitbuffer.find_repeated_row(4, 42)
    if r < 0 or bitbuffer.bits_per_row[r] != 42:
        return DECODE_ABORT_LENGTH
    # remove the two leading 0-bits and align the data
    bitbuffer.extract_bytes(r, 2, b, 40)
    # CRC-4 poly 0x3, init 0x0 over 32 bits then XOR the next 4 bits
    crc = crc4(b, 4, 0x3, 0x0) ^ (b[4] >> 4)
    if crc != (b[4] & 0xf):
        return DECODE_FAIL_MIC
    id_ = b[0]
    battery = b[1] >> 6  # level 0-2
    channel = ((b[1] & 0x30) >> 4) + 1
    temp_raw = ((b[2] & 0x0f) << 8) | (b[2] & 0xf0) | (b[1] & 0x0f)
    humidity = ((b[3] & 0x0f) << 4) | ((b[3] & 0xf0) >> 4)
    temp_f = f32((temp_raw - 900) * f32(0.1))
    flags = (b[1] & 0xc0) | (b[4] >> 4)
    battery = 100 if battery == 2 else battery * 10  # level 0,1,2 -> 0,10,100
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Kedsum-TH",
        "id", "ID", DATA_INT, id_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery level", DATA_DOUBLE, f32(battery * f32(0.01)),
        "flags", "Flags2", DATA_INT, flags,
        "temperature_F", "Temperature", DATA_FORMAT, "%.2f F", DATA_DOUBLE, temp_f,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
