"""Oria WA150KM temperature sensor decoder.

Ported from rtl_433 src/devices/oria_wa150km.c (GPL-2.0-or-later), Copyright (C) 2025 Jan Niklaas Wechselberg.

Manchester coding with G.E. Thomas convention, bit-reflected data. Layout after decoding:
FF FF FF MM ?? CC DD TT II SS ?? CH ?? BB (preamble, message type, channel, device ID, temperature decimal / integer BCD,
sign, checksum (Oregon Scientific v3 style nibble sum), fixed 0x65).
"""
from ..bit_util import f32, reflect_bytes
from ..bitbuffer import BitBuffer
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, OOK_PULSE_PCM)
from ..output import data_make
from ..registry import device

ORIA_WA150KM_BITLEN = 227


def oria_nibble(m, k):
    """4 bit nibble at nibble-index k (0 = byte 0's high nibble) of a byte array."""
    byte = m[k // 2]
    return (byte >> 4) & 0x0f if k % 2 == 0 else byte & 0x0f


def oria_reflect4(n):
    return ((n & 0x1) << 3) | ((n & 0x2) << 1) | ((n & 0x4) >> 1) | ((n & 0x8) >> 3)


@device(key="oria_wa150km", name="Oria WA150KM freezer and fridge thermometer", modulation=OOK_PULSE_PCM,
        short_width=490, long_width=490, gap_limit=1500, reset_limit=4000,
        priority=10,  # Reduce false positives with Oregon Scientific THGR810
        fields=["model", "id", "channel", "temperature", "mic"])
def oria_wa150km_decode(decoder, bitbuffer):
    # Find a valid row (skipping short preamble rows)
    r = 0
    while r < bitbuffer.num_rows:
        if bitbuffer.bits_per_row[r] == ORIA_WA150KM_BITLEN:
            break
        r += 1
    if r >= bitbuffer.num_rows:
        decoder.logf(2, "oria_wa150km_decode", "No valid row found with %d bits", ORIA_WA150KM_BITLEN)
        return DECODE_ABORT_LENGTH

    # Check warmup bytes before decoding
    b = bitbuffer.bb[r]
    if b[0] != 0xAA or b[1] != 0xAA or b[2] != 0xAA:  # alternating 1/0 pattern before Manchester decoding
        decoder.log(2, "oria_wa150km_decode", "Warmup bytes are not 0xaaaaaa")
        return DECODE_ABORT_EARLY

    # Check last byte (raw data before Manchester decoding)
    if b[bitbuffer.bits_per_row[r] // 8 - 1] != 0x69:
        decoder.log(2, "oria_wa150km_decode", "Last byte is not 0x69")
        return DECODE_ABORT_EARLY

    # Invert the buffer for G.E. Thomas decoding
    bitbuffer.invert()

    # Manchester decode the row
    manchester_buffer = BitBuffer()
    bitbuffer.manchester_decode(r, 0, manchester_buffer, ORIA_WA150KM_BITLEN)

    # Checksum: Oregon Scientific v3 style nibble checksum, computed before reflect_bytes().
    m = manchester_buffer.bb[0]
    sum_ = 0
    for i in range(15):
        sum_ += oria_reflect4(oria_nibble(m, 7 + i))
    chk_calc = sum_ & 0xff
    chk_recv = oria_reflect4(oria_nibble(m, 22)) | (oria_reflect4(oria_nibble(m, 23)) << 4)
    if chk_calc != chk_recv:
        decoder.logf(1, "oria_wa150km_decode", "Checksum invalid %02x != %02x", chk_calc, chk_recv)
        return DECODE_FAIL_MIC

    # Reflect bits in each byte
    reflect_bytes(manchester_buffer.bb[0], (manchester_buffer.bits_per_row[0] + 7) // 8)

    b = manchester_buffer.bb[0]

    # Extract channel (upper nibble + 1)
    channel = ((b[5] >> 4) & 0x0F) + 1

    # Extract device ID
    device_id = b[6]

    # Extract temperature: BCD of byte 8 (tens+ones) plus the decimal from byte 7
    temperature = f32((((b[8] >> 4) & 0x0F) * 10 + (b[8] & 0x0F)) + f32(((b[7] >> 4) & 0x0F) * f32(0.1)))
    # Check sign byte (bit 4)
    if b[9] & 0x08:
        temperature = -temperature

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Oria-WA150KM",
        "id", "", DATA_INT, device_id,
        "channel", "", DATA_INT, channel,
        "temperature", "", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temperature,
        "mic", "", DATA_STRING, "CHECKSUM"))
    return 1
