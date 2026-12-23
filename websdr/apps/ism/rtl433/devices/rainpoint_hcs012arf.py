"""RainPoint HCS012ARF Rain Gauge sensor.

Ported from rtl_433 src/devices/rainpoint_hcs012arf.c (GPL-2.0-or-later), Copyright (C) 2021 Christian W. Zuckschwerdt
<zany@triq.net>, Copyright (C) 2025 Bruno OCTAU (ProfBoc75).

Ten packets with Manchester coded data, reflected: HH [II II II II FB FF RR RR] SS (header 0xa5, 32 bit id, flags,
little-endian rain counter, byte sum).
"""
from ..bit_util import add_bytes, f32, reflect_bytes
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="rainpoint_hcs012arf", name="RainPoint HCS012ARF Rain Gauge sensor", modulation=OOK_PULSE_PCM,
        short_width=320, long_width=320, reset_limit=1000, gap_limit=700,
        fields=["model", "id", "flags1", "flags2", "battery_ok", "rain_mm", "rain_counter", "mic"])
def rainpoint_hcs012arf_decode(decoder, bitbuffer):
    # Find repeats
    row = bitbuffer.find_repeated_row(4, 163)
    if row < 0:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[row] > 163:
        return DECODE_ABORT_LENGTH

    msg = BitBuffer()
    bitbuffer.manchester_decode(row, 0, msg, 10 * 2 * 8)  # including header
    msg.invert()

    b = msg.bb[0]
    reflect_bytes(b, 10)

    if b[0] != 0xa5:  # header = 0xa5, could be 0xa4 when MC Zero bit decoded
        return DECODE_ABORT_EARLY

    decoder.log_bitrow(2, "rainpoint_hcs012arf_decode", b, 10 * 8, "MC and Reflect decoded")

    # Checksum, header not part of the sum
    sum_ = add_bytes(b[1:9], 8)
    if (sum_ & 0xff) != b[9]:
        decoder.logf(2, "rainpoint_hcs012arf_decode", "Checksum failed %04x vs %04x", b[9], sum_)
        return DECODE_FAIL_MIC

    id_ = (b[4] << 24) | (b[3] << 16) | (b[2] << 8) | b[1]  # just a guess, little-endian
    flags1 = b[5]  # may contains 1 bit MSB for Rain Gauge
    bat_low = (flags1 & 0x02) >> 1
    flags2 = b[6]  # may contains 1 bit MSB for Rain Gauge
    rain_raw = (b[8] << 8) | b[7]  # little-endian
    rain_mm = f32(rain_raw * f32(1.179))  # 7.5 ml bucket, 9 cm funnel

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "RainPoint-HCS012ARF",
        "id", "", DATA_INT, id_,
        "flags1", "Flags 1", DATA_FORMAT, "%02x", DATA_INT, flags1 >> 2,  # remove battery flags
        "flags2", "Flags 2", DATA_FORMAT, "%02x", DATA_INT, flags2,
        "battery_ok", "Battery", DATA_INT, int(not bat_low),
        "rain_mm", "Total rainfall", DATA_FORMAT, "%.1f mm", DATA_DOUBLE, rain_mm,
        "rain_counter", "Rain counter", DATA_INT, rain_raw,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
