"""Fine Offset Electronics WN34 temperature sensor (also WN34S/L/D, Froggit DP150/DP35, Ecowitt WN38).

Ported from rtl_433 src/devices/fineoffset_wn34.c (GPL-2.0-or-later), Copyright (C) 2022 @anthyz.

Preamble is aaaa aaaa, sync word is 2dd4. Packet layout:

    YY II II II ST TT BB XX AA ZZ ZZ
"""
from ..bit_util import add_bytes, crc8, f32, s16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="fineoffset_wn34", name="Fine Offset Electronics WN34S/L/D, WN38 and Froggit DP150/D35 temperature sensor",
        modulation=FSK_PULSE_PCM, short_width=58, long_width=58, reset_limit=2500,
        fields=["model", "id", "battery_ok", "battery_mV", "temperature_C", "mic"])
def fineoffset_wn34_decode(decoder, bitbuffer):
    fn = "fineoffset_wn34_decode"
    preamble = bytes([0xAA, 0x2D, 0xD4])
    b = bytearray(9)

    bit_offset = bitbuffer.search(0, 0, preamble, len(preamble) * 8) + len(preamble) * 8
    if bit_offset + len(b) * 8 > bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        decoder.log_bitbuffer(2, fn, bitbuffer, "short package. Row length: %u. Header index: %u" % (
            bitbuffer.bits_per_row[0], bit_offset))
        return DECODE_ABORT_LENGTH

    bitbuffer.extract_bytes(0, bit_offset, b, len(b) * 8)

    decoder.log_bitrow(1, fn, b, len(b) * 8, "")

    # Verify family code
    if b[0] != 0x34 and b[0] != 0x38:
        decoder.logf(2, fn, "Msg family unknown: %02x", b[0])
        decoder.log_bitbuffer(2, fn, bitbuffer, "Row length(bits_per_row[0]): %u" % bitbuffer.bits_per_row[0])
        return DECODE_ABORT_EARLY

    # Verify checksum, same as other FO Stations: Reverse 1Wire CRC (poly 0x131)
    crc = crc8(b, 7, 0x31, 0x00)
    chk = add_bytes(b, 8) & 0xFF

    if crc != b[7] or chk != b[8]:
        decoder.logf(2, fn, "Checksum error: %02x %02x", crc, chk)
        return DECODE_FAIL_MIC

    # Decode data
    id_ = (b[1] << 16) | (b[2] << 8) | b[3]
    temp_raw = s16((b[4] & 0x0F) << 12 | b[5] << 4)  # use sign extend
    sub_type = (b[4] & 0xF0) >> 4
    decoder.logf(1, fn, "subtype : %d", sub_type)

    if sub_type == 4:  # WN34D
        temperature = f32((temp_raw >> 4) * f32(0.1))  # scale by 10 only.
    else:  # WN34L/WN34S ...
        temperature = f32(f32((temp_raw >> 4) * f32(0.1)) - 40)  # scale by 10, offset 40

    battery_mv = (b[6] & 0x7f) * 20  # mV

    # A 5 bar battery indicator is shown in the Ecowitt WS View app; battery_mv maps non-linearly to the bars.
    # battery_ok maps battery bars from 0 to 1 where 1 bar = 0 and 5 bars = 1.
    if battery_mv > 1440:
        battery_bars = 5
    elif battery_mv > 1380:
        battery_bars = 4
    elif battery_mv > 1300:
        battery_bars = 3
    elif battery_mv > 1200:
        battery_bars = 2
    else:
        battery_bars = 1

    battery_ok = f32((battery_bars - 1) * f32(0.25))

    decoder.output_data(data_make(
        "model", "", DATA_COND, b[0] == 0x38, DATA_STRING, "Fineoffset-WN38",
        "model", "", DATA_COND, b[0] == 0x34 and sub_type != 4, DATA_STRING, "Fineoffset-WN34",
        "model", "", DATA_COND, b[0] == 0x34 and sub_type == 4, DATA_STRING, "Fineoffset-WN34D",
        "id", "ID", DATA_FORMAT, "%x", DATA_INT, id_,
        "battery_ok", "Battery level", DATA_FORMAT, "%.1f", DATA_DOUBLE, battery_ok,
        "battery_mV", "Battery Voltage", DATA_FORMAT, "%d mV", DATA_INT, battery_mv,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
