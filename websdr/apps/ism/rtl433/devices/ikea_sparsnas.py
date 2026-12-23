"""IKEA Sparsnäs Energy Meter Monitor.

Ported from rtl_433 src/devices/ikea_sparsnas.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors
(decryption, CRC and value extraction from https://github.com/strigeus/sparsnas_decoder and https://github.com/kodarn/Sparsnas).

Stateful: the sensor ID is discovered via brute-force decryption on the first packet and cached for subsequent
invocations (here in ``decoder.decode_ctx``). The data is sent using CPFSK modulation; the preamble is 0xAAAA, the sync
word 0xD201. Packet: length 0x11, sender_id_lo, unknown, major 0x07, minor 0x0E, sender_id (4), sequence (2),
effect (2), pulses (4), battery (1), CRC16 (2) of bytes 0-17. The sender ID is part of the encryption key.
"""
from ..bit_util import crc16, f32
from ..constants import (DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

IKEA_SPARSNAS_MESSAGE_BITLEN = 160  # 20 bytes incl 8 bit length, 8 bit address, 128 bits data, and 16 bits of CRC
IKEA_SPARSNAS_MESSAGE_BYTELEN = (IKEA_SPARSNAS_MESSAGE_BITLEN + 7) // 8
IKEA_SPARSNAS_MESSAGE_BITLEN_MAX = 260  # Just for early sanity checks
IKEA_SPARSNAS_PREAMBLE_BITLEN = 32
IKEA_SPARSNAS_CRC_INIT = 0xffff
IKEA_SPARSNAS_CRC_POLY = 0x8005
IKEA_SPARSNAS_ID_KEY_SUB = 0x5D38E8CB
ikea_sparsnas_pulses_per_kwh = 1000


def ikea_sparsnas_brute_force_encryption(buffer):
    """Find the sender ID by brute force; same search order and result as the C nested loops (the innermost k4
    loop is solved directly)."""
    b5, b6, b7, b8 = buffer[5], buffer[6], buffer[7], buffer[8]
    battery_enc = buffer[17]
    d3 = b8 ^ 0x47
    for k0 in range(0xFF):
        d0 = b5 ^ k0
        if d0 > 0x0F:  # will result in sensor_id > 999999
            continue  # DECODE_FAIL_SANITY
        for k1 in range(0xFF):
            d1 = b6 ^ k1
            for k2 in range(0xFF):
                d2 = b7 ^ k2
                battery_dec = battery_enc ^ k2
                dec_sensor_id = (d0 << 24 | d1 << 16 | d2 << 8 | d3) & 0xFFFFFFFF
                if dec_sensor_id > 999999:  # sensor id is at most 6 digits
                    continue  # DECODE_FAIL_SANITY
                # key_sensor_id = (k0 << 24 | k4 << 16 | k2 << 8 | k1) + SUB must equal dec_sensor_id for some k4 < 0xFF
                target = (dec_sensor_id - IKEA_SPARSNAS_ID_KEY_SUB) & 0xFFFFFFFF
                k4 = (target >> 16) & 0xFF
                if ((target >> 24) == k0 and ((target >> 8) & 0xFF) == k2 and (target & 0xFF) == k1
                        and k4 < 0xFF and battery_dec <= 100):
                    return dec_sensor_id
    return 0


@device(key="ikea_sparsnas", name="IKEA Sparsnas Energy Meter Monitor", modulation=FSK_PULSE_PCM, short_width=27,
        long_width=27, gap_limit=1000, reset_limit=3000,
        fields=["model", "id", "sequence", "battery_ok", "pulses_per_kwh", "cumulative_kWh", "effect", "pulses", "mode",
                "mic"])
def ikea_sparsnas_decode(decoder, bitbuffer):
    preamble_pattern = bytes([0xAA, 0xAA, 0xD2, 0x01])
    if (bitbuffer.bits_per_row[0] < IKEA_SPARSNAS_MESSAGE_BITLEN
            or bitbuffer.bits_per_row[0] > IKEA_SPARSNAS_MESSAGE_BITLEN_MAX):
        decoder.log_bitbuffer(2, "ikea_sparsnas_decode", bitbuffer,
                              "Too short or too long packet received. Expected %d, received %d" % (
                                  IKEA_SPARSNAS_MESSAGE_BITLEN, bitbuffer.bits_per_row[0]))
        return DECODE_ABORT_LENGTH
    # Look for preamble
    bitpos = bitbuffer.search(0, 0, preamble_pattern, IKEA_SPARSNAS_PREAMBLE_BITLEN)
    if (bitbuffer.bits_per_row[0] == bitpos) or (bitpos + IKEA_SPARSNAS_MESSAGE_BITLEN > bitbuffer.bits_per_row[0]):
        decoder.log_bitbuffer(2, "ikea_sparsnas_decode", bitbuffer,
                              "malformed package, preamble not found. (Expected 0xAAAAD201)")
        return DECODE_ABORT_EARLY
    # extract message, discarding preamble
    buffer = bytearray(IKEA_SPARSNAS_MESSAGE_BYTELEN)
    bitbuffer.extract_bytes(0, bitpos + IKEA_SPARSNAS_PREAMBLE_BITLEN, buffer, IKEA_SPARSNAS_MESSAGE_BITLEN)
    # CRC check
    crc_calculated = crc16(buffer, IKEA_SPARSNAS_MESSAGE_BYTELEN - 2, IKEA_SPARSNAS_CRC_POLY, IKEA_SPARSNAS_CRC_INIT)
    crc_received = buffer[18] << 8 | buffer[19]
    if crc_received != crc_calculated:
        decoder.logf(2, "ikea_sparsnas_decode", "CRC check failed (0x%X != 0x%X)", crc_calculated, crc_received)
        return DECODE_FAIL_MIC
    # Decryption (the discovered sensor id is the decoder state of the C static variable)
    ctx = decoder.decode_ctx
    if not ctx.get("sensor_id"):
        decoder.log(2, "ikea_sparsnas_decode", "No sensor ID configured. Brute forcing encryption.")
        ctx["sensor_id"] = ikea_sparsnas_brute_force_encryption(buffer)
        if ctx["sensor_id"]:
            decoder.logf(2, "ikea_sparsnas_decode",
                         "Found valid sensor ID %06u. Might be invalid if values are incorrect.", ctx["sensor_id"])
        else:
            decoder.log(2, "ikea_sparsnas_decode", "No valid sensor ID found.")
    sensor_id = ctx.get("sensor_id", 0)
    decrypted = bytearray(18)
    sensor_id_sub = (sensor_id - IKEA_SPARSNAS_ID_KEY_SUB) & 0xFFFFFFFF
    key = [(sensor_id_sub >> 24) & 0xFF, sensor_id_sub & 0xFF, (sensor_id_sub >> 8) & 0xFF, 0x47,
           (sensor_id_sub >> 16) & 0xFF]
    for i in range(5):
        decrypted[i] = buffer[i]
    for i in range(13):
        decrypted[5 + i] = buffer[5 + i] ^ key[i % 5]
    # Additional integrity checks
    rcv_sensor_id = (decrypted[5] << 24 | decrypted[6] << 16 | decrypted[7] << 8 | decrypted[8]) & 0xFFFFFFFF
    decoder.logf(2, "ikea_sparsnas_decode", "Received sensor id: %06u", rcv_sensor_id)
    if rcv_sensor_id != sensor_id:
        decoder.logf(2, "ikea_sparsnas_decode",
                     "Malformed package or wrong sensor id. Sensor id (%06u) but sender (%d).", rcv_sensor_id,
                     sensor_id)
    if (not sensor_id) or (rcv_sensor_id != sensor_id):
        decoder.output_data(data_make(
            "model", "Model", DATA_STRING, "Ikea-Sparsnas",
            "id", "Sensor ID", DATA_INT, sensor_id,
            "mic", "Integrity", DATA_STRING, "CRC"))
        return 1
    if decrypted[0] != 0x11:
        decoder.logf(2, "ikea_sparsnas_decode", "Message malformed (byte0=%X expected %X)", decrypted[0], 0x11)
        return DECODE_FAIL_SANITY
    if decrypted[3] != 0x07:
        decoder.logf(2, "ikea_sparsnas_decode", "Message malformed (byte3=%X expected %X)", decrypted[0], 0x07)
        return DECODE_FAIL_SANITY
    # Value extraction and interpretation
    sequence_number = decrypted[9] << 8 | decrypted[10]
    effect = decrypted[11] << 8 | decrypted[12]
    pulses = (decrypted[13] << 24 | decrypted[14] << 16 | decrypted[15] << 8 | decrypted[16]) & 0xFFFFFFFF
    battery = decrypted[17]
    mode = decrypted[4] ^ 0x0f
    cumulative_kwh = f32(f32(pulses) / f32(ikea_sparsnas_pulses_per_kwh))
    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Ikea-Sparsnas",
        "id", "Sensor ID", DATA_INT, rcv_sensor_id,
        "sequence", "Sequence Number", DATA_INT, sequence_number,
        "battery_ok", "Battery level", DATA_DOUBLE, f32(battery * f32(0.01)),  # 0-100
        "pulses_per_kWh", "Pulses per kWh", DATA_INT, ikea_sparsnas_pulses_per_kwh,
        "cumulative_kWh", "Cumulative kWh", DATA_FORMAT, "%7.3fkWh", DATA_DOUBLE, cumulative_kwh,
        "effect", "Effect", DATA_FORMAT, "%dW", DATA_INT, effect,
        "pulses", "Pulses", DATA_INT, pulses,
        "mode", "Mode", DATA_INT, mode,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
