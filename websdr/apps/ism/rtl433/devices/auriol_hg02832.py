"""Lidl Auriol HG02832 sensor, also Rubicson 48957 (and the newer HG05124A-DCF).

Ported from rtl_433 src/devices/auriol_hg02832.c (GPL-2.0-or-later), Copyright (C) 2019 Christian W. Zuckschwerdt.

PWM with 252 us short, 612 us long, and 860 us sync. Data layout ``II HH F TTT CC``: id, humidity, flags (battery,
tx-button, channel), 12 bit temperature x10, checksum (CRC-8 poly 0x31 with the key reset for every byte).
"""
from ..bit_util import crc8, f32, s16
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="auriol_hg02832", name="Auriol HG02832, HG05124A-DCF, Rubicson 48957 temperature/humidity sensor",
        modulation=OOK_PULSE_PWM, short_width=252, long_width=612, sync_width=860, gap_limit=750,
        reset_limit=62990,  # 61ms packet gap
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "button", "mic"])
def auriol_hg02832_decode(decoder, bitbuffer):
    if bitbuffer.num_rows != 2:
        return DECODE_ABORT_EARLY
    if bitbuffer.bits_per_row[0] != 1 or bitbuffer.bits_per_row[1] != 40:
        return DECODE_ABORT_LENGTH

    bitbuffer.invert()
    b = bitbuffer.bb[1]

    # They tried to implement CRC-8 poly 0x31, but (accidentally?) reset the key every new byte.
    d0 = b[0] ^ b[1] ^ b[2] ^ b[3]
    chk = crc8(bytes([d0]), 1, 0x31, 0x53) ^ b[4]
    if chk:
        return DECODE_FAIL_MIC  # prevent false positive checksum

    id_ = b[0]
    humidity = b[1]
    batt_low = b[2] >> 7
    button = (b[2] & 0x40) >> 6
    channel = (b[2] & 0x30) >> 4
    temp_raw = s16(((b[2] & 0x0f) << 12) | (b[3] << 4))  # uses sign extend
    temp_c = f32((temp_raw >> 4) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Auriol-HG02832",
        "id", "", DATA_INT, id_,
        "channel", "", DATA_INT, channel + 1,
        "battery_ok", "Battery", DATA_INT, int(not batt_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%.0f %%", DATA_DOUBLE, float(humidity),
        "button", "Button", DATA_INT, button,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
