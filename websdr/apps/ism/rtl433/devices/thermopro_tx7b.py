"""ThermoPro TX-7B Outdoor Thermometer Hygrometer.

Ported from rtl_433 src/devices/thermopro_tx7b.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import f32, lfsr_digest8_reverse
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="thermopro_tx7b", name="ThermoPro TX-7B Outdoor Thermometer Hygrometer", modulation=FSK_PULSE_PCM,
        short_width=108, long_width=108, reset_limit=1500,
        fields=["model", "id", "battery_ok", "button", "channel", "flags", "temperature_C", "humidity", "mic"])
def thermopro_tx7b_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0x55, 0x2d, 0xd4])  # 0xd2, removed to increase success

    b = bytearray(9)

    if bitbuffer.num_rows > 1:
        decoder.logf(1, "thermopro_tx7b_decode", "Too many rows: %d", bitbuffer.num_rows)
        return DECODE_FAIL_SANITY
    msg_len = bitbuffer.bits_per_row[0]

    if msg_len > 260:
        decoder.logf(1, "thermopro_tx7b_decode", "Packet too long: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    offset = bitbuffer.search(0, 0, preamble_pattern, len(preamble_pattern) * 8)

    if offset >= msg_len:
        decoder.log(1, "thermopro_tx7b_decode", "Sync word not found")
        return DECODE_ABORT_EARLY

    if (msg_len - offset) < 96:
        decoder.logf(1, "thermopro_tx7b_decode", "Packet too short: %d bits", msg_len)
        return DECODE_ABORT_LENGTH

    offset += len(preamble_pattern) * 8
    bitbuffer.extract_bytes(0, offset, b, 9 * 8)

    # checksum is a Galois bit reflect and byte reflect, gen 0x98, key 0x25, final XOR 0x00
    checksum = lfsr_digest8_reverse(b, 8, 0x98, 0x25)

    if checksum != b[8]:
        decoder.logf(1, "thermopro_tx7b_decode", "Checksum error, calculated %x, expected %x", checksum, b[8])
        return DECODE_FAIL_MIC

    decoder.log_bitrow(2, "thermopro_tx7b_decode", b, 72, "MSG")

    id_ = b[0]
    channel = ((b[1] & 0x30) >> 4) + 1
    low_bat = b[1] >> 7
    tx_button = (b[1] & 0x40) >> 6
    flags = b[1] & 0xF
    temp_raw = (b[2] << 4) | ((b[3] & 0xF0) >> 4)
    humidity = b[4]
    temp = f32((temp_raw - 400) * f32(0.1))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "ThermoPro-TX7B",
        "id", "", DATA_FORMAT, "%02x", DATA_INT, id_,
        "battery_ok", "Battery", DATA_INT, int(not low_bat),
        "button", "Button", DATA_INT, tx_button,
        "channel", "Channel", DATA_INT, channel,
        "flags", "Flags", DATA_FORMAT, "%04b", DATA_INT, flags,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp,
        "humidity", "Humidity", DATA_FORMAT, "%d %%", DATA_INT, humidity,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1
