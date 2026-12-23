"""Fine Offset Electronics WH43 air quality sensor.

Ported from rtl_433 src/devices/fineoffset_wh43.c (GPL-2.0-or-later), Copyright (C) 2025 Christian W. Zuckschwerdt
<zany@triq.net>, analysis by @andrewjmcginnis.

FSK PCM. Data layout (after preamble aa2dd4): ``FF II II II ?P PP ?A AA CC BB``.
"""
from ..bit_util import add_bytes, crc8
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="fineoffset_wh43", name="Fine Offset Electronics WH43 air quality sensor", modulation=FSK_PULSE_PCM,
        short_width=58, long_width=58, reset_limit=2500,
        fields=["model", "id", "battery_ok", "battery_pct", "ext_power", "pm2_5_ug_m3", "estimated_pm10_0_ug_m3",
                "mic"])
def fineoffset_wh43_decode(decoder, bitbuffer):
    fn = "fineoffset_wh43_decode"
    preamble = bytes([0xAA, 0x2D, 0xD4])

    bit_offset = bitbuffer.search(0, 0, preamble, len(preamble) * 8) + len(preamble) * 8
    b = bytearray(10)
    if bit_offset + len(b) * 8 > bitbuffer.bits_per_row[0]:  # Did not find a big enough package
        decoder.log_bitbuffer(1, fn, bitbuffer, "short package. Row length: %u. Header index: %u" % (
            bitbuffer.bits_per_row[0], bit_offset))
        return DECODE_ABORT_LENGTH
    bitbuffer.extract_bytes(0, bit_offset, b, len(b) * 8)

    # Check first byte for our type code
    if b[0] != 0x43:
        decoder.logf(1, fn, "Not our device type: %02x", b[0])
        return DECODE_ABORT_EARLY

    decoder.log_bitrow(2, fn, b, len(b) * 8, "Payload data")

    crc = crc8(b, 8, 0x31, 0x00)  # Compute CRC over first 8 bytes.
    sum_ = add_bytes(b, 9) & 0xff
    if crc != b[8] or sum_ != b[9]:
        decoder.logf(1, fn, "Checksum error: %02x %02x", crc, sum_)
        return DECODE_FAIL_MIC

    id_ = (b[1] << 16) | (b[2] << 8) | b[3]  # 24-bit ID
    pm25 = ((b[4] & 0x3F) << 8) | b[5]
    pm100 = ((b[6] & 0x3F) << 8) | b[7]
    batt_bars = ((b[4] & 0x40) >> 4) | ((b[6] & 0xC0) >> 6)
    ext_power = int(batt_bars == 6)
    batt_lvl = min(batt_bars * 20, 100)  # cap for external power

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Fineoffset-WH43",
        "id", "ID", DATA_FORMAT, "%06x", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(batt_bars > 1),  # Level 1 means "Low"
        "battery_pct", "Battery level", DATA_INT, batt_lvl,
        "ext_power", "External Power", DATA_INT, ext_power,
        "pm2_5_ug_m3", "2.5um Fine PM", DATA_FORMAT, "%d ug/m3", DATA_INT, pm25 // 10,
        "estimated_pm10_0_ug_m3", "Estimate of 10um Coarse PM", DATA_FORMAT, "%d ug/m3", DATA_INT, pm100 // 10,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
