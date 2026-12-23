"""Decoder for Acurite Grill/Meat Thermometer 01185M.

Ported from rtl_433 src/devices/acurite_01185m.c (GPL-2.0-or-later), Copyright (C) 2021 Christian W. Zuckschwerdt
<zany@triq.net>, based on work by Joe "exeljb".

- 56 bit PWM data, short is 840 us pulse, 2028 us gap, long is 2070 us pulse, 800 us gap, sync is 6600 us pulse
- there is no packet gap and 8 repeats, data is inverted (short=0, long=1) and byte-reflected

Data layout: II BC MM MM TT TT XX (ID, battery-low + random channel, temperature 1 (meat) and 2 (ambient) in
F x10 +900, 8 bit checksum, add with carry).
"""
from ..bit_util import add_bytes, f32, reflect_bytes
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="acurite_01185m", name="Acurite Grill/Meat Thermometer 01185M", modulation=OOK_PULSE_PWM,
        short_width=840, long_width=2070, sync_width=6600, gap_limit=3000, reset_limit=6000,
        fields=["model", "id", "channel", "battery_ok", "temperature_1_F", "temperature_2_F", "mic"])
def acurite_01185m_decode(decoder, bitbuffer):
    result = 0
    bitbuffer.invert()

    # Output the first valid row
    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] != 56:
            result = DECODE_ABORT_LENGTH
            continue
        b = bitbuffer.bb[row]
        reflect_bytes(b, 7)
        decoder.log_bitrow(2, "acurite_01185m_decode", b, 7 * 8, "")

        # Verify checksum, add with carry
        total = add_bytes(b, 6)
        if (total & 0xff) != b[6]:
            decoder.log_bitrow(1, "acurite_01185m_decode", b, 7 * 8, "bad checksum")
            result = DECODE_FAIL_MIC
            continue

        # A sanity check to detect some false positives (a row of 56 "0"s has a '0' checksum as well).
        if total == 0:
            return DECODE_FAIL_SANITY

        id_ = b[0]
        batt_low = b[1] >> 7
        channel = b[1] & 0x0f
        temp1_raw = (b[2] << 8) | b[3]
        temp2_raw = (b[4] << 8) | b[5]
        temp1_ok = 200 < temp1_raw < 7000
        temp2_ok = 200 < temp2_raw < 7000
        temp1_f = f32((temp1_raw - 900) * f32(0.1))
        temp2_f = f32((temp2_raw - 900) * f32(0.1))

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Acurite-01185M",
            "id", "", DATA_INT, id_,
            "channel", "", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, int(not batt_low),
            "temperature_1_F", "Meat", DATA_COND, temp1_ok, DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp1_f,
            "temperature_2_F", "Ambient", DATA_COND, temp2_ok, DATA_FORMAT, "%.1f F", DATA_DOUBLE, temp2_f,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        return 1

    # Only returns the latest result, but better than nothing.
    return result
