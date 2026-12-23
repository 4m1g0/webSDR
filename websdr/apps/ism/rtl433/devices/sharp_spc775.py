"""Decoder for Sharp SPC775 weather station.

Ported from rtl_433 src/devices/sharp_spc775.c (GPL-2.0-or-later), Copyright (C) 2020 Daniel Drown.

FSK PWM, 917.2 MHz, 725 us per symbol (225 us high for 0, 425 us high for 1), data repeated 3x per transmission,
48 bits: sync 0xa5, id, battery bit, 12 bit signed 0.1C temperature, humidity %, digest checksum. Generic equivalent:
``-f 917.2M -s 250k -R 0 -X n=sharp,m=FSK_PWM,s=225,l=425,y=4000,g=2900,r=150000,invert,bits=48,preamble={8}a5``.
"""
from ..bit_util import f32, lfsr_digest8_reflect, s16, xor_bytes
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="sharp_spc775", name="Sharp SPC775 weather station", modulation=FSK_PULSE_PWM, short_width=225,
        long_width=425, gap_limit=2900, reset_limit=10000,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "mic"])
def sharp_spc775_decode(decoder, bitbuffer):
    preamble = bytes([0xa5])
    b = bytearray(6)

    # Invert data for processing
    bitbuffer.invert()

    # transmission repeats 3x, require at least 2 identical rows
    r = bitbuffer.find_repeated_row(2, 48)
    if r < 0:
        return DECODE_ABORT_EARLY

    pos = bitbuffer.search(r, 0, preamble, len(preamble) * 8)
    if pos + 6 * 8 > bitbuffer.bits_per_row[r]:
        return DECODE_FAIL_SANITY
    bitbuffer.extract_bytes(r, pos, b, 6 * 8)

    id_ = b[1]  # changes on each power cycle
    battery_low = b[2] & 0x80  # High bit is low battery indicator
    temp_raw = s16(((b[2] & 0x0f) << 12) | (b[3] << 4))  # uses sign-extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))  # Convert sign extended int to float
    humidity = b[4]  # Simple 0-100 RH
    chk_digest = b[5]

    chk_calc = xor_bytes(b, 5)
    chk_expected = lfsr_digest8_reflect(bytes([chk_calc]), 1, 0x31, 0x31)

    if chk_expected != chk_digest:
        return DECODE_FAIL_MIC
    if humidity > 100:
        return DECODE_FAIL_SANITY

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Sharp-SPC775",
        "id", "", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
