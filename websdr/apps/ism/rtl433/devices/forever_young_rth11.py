"""Forever Young RTH11 "RF433 Temp & Humidity Sensor".

Ported from rtl_433 src/devices/forever_young_rth11.c (GPL-2.0-or-later), Copyright (C) 2026 dktzde.

FSK 433.92 MHz, pulse always ~416 us, gap 416 us (0) or 832 us (1) (PPM on the gap). Sliced as FSK_PULSE_PCM and the PPM
symbols (01 = 0, 001 = 1) decoded with extract_bits_symbols(). 80 bit packet, each byte LSB first (after reversing):

    PP HH LL II II TT FT HH CC KK        (K: CRC-8 poly 0x59 init 0x00 over bytes 2..8, XOR 0xe4)
"""
from ..bit_util import crc8, extract_bits_symbols, f32, reflect_bytes
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

RTH11_BITS = 80
RTH11_PREAMBLE_BITS = 31
RTH11_ROW_MIN = 161  # 80 x "01" and the leading pulse
RTH11_ROW_MAX = 260  # 80 x "001", the leading pulse and the next sync pulse
RTH11_SYMBOL_ZERO = 0x40000000 | 2  # "01"
RTH11_SYMBOL_ONE = 0x20000000 | 3  # "001"

_PREAMBLE = bytes([0xa5, 0x29, 0x4a, 0x52])  # 12 x "01" / "001" symbols, 0x555 as sent


@device(key="forever_young_rth11", name="Forever Young RTH11 temperature and humidity sensor",
        modulation=FSK_PULSE_PCM, short_width=416, long_width=416, gap_limit=2000,  # the sync gap is 3.2 ms
        reset_limit=4000,
        fields=["model", "id", "battery_ok", "temperature_C", "humidity", "button", "counter", "flags", "mic"])
def forever_young_rth11_decode(decoder, bitbuffer):
    fn = "forever_young_rth11_decode"

    # The sync gap splits the repeats into rows.
    row = bitbuffer.find_repeated_row(2, RTH11_ROW_MIN)
    if row < 0:
        return DECODE_ABORT_EARLY
    length = bitbuffer.bits_per_row[row]
    if length > RTH11_ROW_MAX:
        return DECODE_ABORT_LENGTH
    pos = bitbuffer.search(row, 0, _PREAMBLE, RTH11_PREAMBLE_BITS)
    if pos + RTH11_PREAMBLE_BITS + 68 > length:
        return DECODE_ABORT_LENGTH

    # Decode the PPM symbols "01" = 0 and "001" = 1, starting with the 12 preamble bits 0x555.
    b = bytearray(RTH11_ROW_MAX // 16 + 1)
    n = extract_bits_symbols(bitbuffer.bb[row], pos + 1, length - pos - 1, RTH11_SYMBOL_ZERO, RTH11_SYMBOL_ONE, 0, b)
    # The gap of the very last bit is sometimes not seen at the end of a row,
    # accept a missing last bit here (it stays 0) and let the CRC decide below.
    if n < RTH11_BITS - 1:
        return DECODE_ABORT_LENGTH
    reflect_bytes(b, RTH11_BITS // 8)

    if b[0] != 0xaa:
        return DECODE_ABORT_EARLY

    crc = crc8(b[2:], 7, 0x59, 0x00) ^ 0xe4
    # A long last gap (1 bit) can be lost or read as a short one at the end of the packet:
    # if the last bit (MSB of the CRC byte after reflecting) is 0 and the CRC matches with 1, accept it.
    if crc != b[9] and not (b[9] & 0x80) and crc == (b[9] | 0x80):
        decoder.log(2, fn, "Last bit restored by CRC")
        b[9] |= 0x80
    if crc != b[9]:
        decoder.logf(2, fn, "CRC mismatch, calculated %02x, received %02x", crc, b[9])
        return DECODE_FAIL_MIC

    id_ = (b[3] << 8) | b[4]
    temp_raw = ((b[6] & 0x0f) << 8) | b[5]
    flags = b[6] >> 4
    humidity = b[7] & 0x7f
    button = b[7] >> 7
    counter = b[8]
    if temp_raw > 2047:
        temp_raw -= 4096
    temp_c = f32(temp_raw * f32(0.1))

    # Sanity: specified -20 to 60 C, 0 to 99 %
    if temp_c < -40.0 or temp_c > 80.0 or humidity > 100:
        decoder.logf(2, fn, "Implausible values %.1f C, %d %%", temp_c, humidity)
        return DECODE_FAIL_SANITY

    # The flags are not visible for negative temperatures.
    battery_known = temp_raw >= 0
    battery_low = flags & 0x8

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "ForeverYoung-RTH11",
        "id", "ID", DATA_INT, id_,
        "battery_ok", "Battery", DATA_COND, battery_known, DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "button", "Button", DATA_COND, button, DATA_INT, button,
        "counter", "Counter", DATA_INT, counter,
        "flags", "Flags", DATA_FORMAT, "%x", DATA_INT, flags,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
