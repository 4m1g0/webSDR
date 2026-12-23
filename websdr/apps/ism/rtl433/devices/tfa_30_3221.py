"""TFA Dostmann 30.3221.02 T/H Outdoor Sensor (also 30.3249.02).

Ported from rtl_433 src/devices/tfa_30_3221.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, lfsr_digest8_reflect
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


@device(key="tfa_30_3221", name="TFA Dostmann 30.3221.02 T/H Outdoor Sensor (also 30.3249.02)",
        modulation=OOK_PULSE_PWM, short_width=235, long_width=480, reset_limit=850, sync_width=836,
        priority=10,  # This is the same as LaCrosse-TX141THBv2
        fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "sendmode", "mic"])
def tfa_303221_callback(decoder, bitbuffer):
    # Device send 4 row, checking for two repeated
    row = bitbuffer.find_repeated_row(4 if bitbuffer.num_rows > 4 else 2, 40)
    if row < 0:
        return DECODE_ABORT_EARLY

    # Checking for right number of bits per row
    if bitbuffer.bits_per_row[row] > 41:
        return DECODE_ABORT_LENGTH

    bitbuffer.invert()
    b = bitbuffer.bb[row]

    device_ = b[0]

    # Sanity Check
    if device_ == 0:
        return DECODE_FAIL_SANITY

    # Validate checksum
    observed_checksum = b[4]
    computed_checksum = lfsr_digest8_reflect(b, 4, 0x31, 0xf4)
    if observed_checksum != computed_checksum:
        return DECODE_FAIL_MIC

    temp_raw = ((b[1] & 0x0F) << 8) | b[2]
    temp_c = f32((temp_raw - 500) * f32(0.1))
    humidity = b[3]
    battery_low = b[1] >> 7
    channel = ((b[1] >> 4) & 3) + 1
    sendmode = (b[1] >> 6) & 1

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "TFA-303221",
        "id", "Sensor ID", DATA_INT, device_,
        "channel", "Channel", DATA_INT, channel,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_FORMAT, "%u %%", DATA_INT, humidity,
        "sendmode", "Test mode", DATA_INT, sendmode,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
