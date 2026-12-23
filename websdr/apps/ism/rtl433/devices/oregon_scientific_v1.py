"""OSv1 Temperature Sensor.

Ported from rtl_433 src/devices/oregon_scientific_v1.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, reverse8
from ..constants import DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, OOK_PULSE_PWM_OSV1
from ..output import data_make
from ..registry import device

OSV1_BITS = 32


@device(key="oregon_scientific_v1", name="OSv1 Temperature Sensor", modulation=OOK_PULSE_PWM_OSV1, short_width=1465,
        sync_width=5780, gap_limit=3500, reset_limit=14000,
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "mic"])
def oregon_scientific_v1_callback(decoder, bitbuffer):
    ret = 0
    nibble = [0] * (OSV1_BITS // 4)
    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] != OSV1_BITS:
            continue  # DECODE_ABORT_LENGTH
        bb = bitbuffer.bb[row]
        raw_cs = 0
        for i in range(OSV1_BITS // 8):
            byte = reverse8(bb[i])
            nibble[i * 2] = byte & 0x0f
            nibble[i * 2 + 1] = byte >> 4
            if i < (OSV1_BITS // 8) - 1:
                raw_cs += nibble[i * 2] + 16 * nibble[i * 2 + 1]

        # No need to decode/extract values for simple test
        if bb[0] == 0xFF and bb[1] == 0xFF and bb[2] == 0xFF and bb[3] == 0xFF:
            decoder.log(2, "oregon_scientific_v1_callback", "DECODE_FAIL_SANITY data all 0xff")
            continue

        checksum = nibble[6] + (nibble[7] << 4)
        # Standard end-around-carry fold; alternate fold from rtl_433 issue 1886. Accept either.
        cs_fold = (raw_cs & 0xFF) + (raw_cs >> 8)
        cs_alt = (raw_cs + 1 if raw_cs > 0x180 else raw_cs) & 0xFF
        # reject 0x00 checksums to reduce false positives
        if not checksum or (checksum != cs_fold and checksum != cs_alt):
            continue  # DECODE_FAIL_MIC

        sid = nibble[0]
        channel = ((nibble[1] >> 2) & 0x03) + 1
        temp_c = f32(f32(f32(nibble[2] * f32(0.1)) + nibble[3]) + f32(nibble[4] * f32(10.0)))
        battery = (nibble[5] >> 3) & 0x01
        sign = (nibble[5] >> 1) & 0x01
        if sign:
            temp_c = -temp_c

        decoder.output_data(data_make(
            "model", "", DATA_STRING, "Oregon-v1",
            "id", "SID", DATA_INT, sid,
            "channel", "Channel", DATA_INT, channel,
            "battery_ok", "Battery", DATA_INT, int(not battery),
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
            "mic", "Integrity", DATA_STRING, "CHECKSUM"))
        ret += 1
    return ret
