"""RadioHead ASK (generic) protocol and Sensible Living Mini-Plant Moisture Sensor.

Ported from rtl_433 src/devices/radiohead_ask.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Default transmitter speed is 2000 bits per second, i.e. 500 us per bit. The symbol encoding (the "4to6 code" comes
from the RadioHead source code) ensures a maximum run (gap) of 4x bit-width. Sensible Living uses 1000 us per bit.
"""
from ..bit_util import crc16lsb, reverse8
from ..constants import (DATA_ARRAY, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PCM)
from ..output import data_array, data_make
from ..registry import device

# Maximum message length (including the headers, byte count and FCS) we are willing to support
RH_ASK_MAX_PAYLOAD_LEN = 67
RH_ASK_HEADER_LEN = 4
RH_ASK_MAX_MESSAGE_LEN = RH_ASK_MAX_PAYLOAD_LEN - RH_ASK_HEADER_LEN - 3

# 4 bit to 6 bit symbol converter table. Each 6-bit symbol has 3 1s and 3 0s with at most 3 consecutive identical bits.
SYMBOLS = (0x0d, 0x0e, 0x13, 0x15, 0x16, 0x19, 0x1a, 0x1c,
           0x23, 0x25, 0x26, 0x29, 0x2a, 0x2c, 0x32, 0x34)


def symbol_6to4(symbol):
    """Convert a 6 bit encoded symbol into its 4 bit decoded equivalent (0xFF if not found)."""
    # bit 5 of the symbol is 1 for the last 8 symbols, 0 for the first 8: only search half the table
    for i in range((symbol >> 2) & 8, 16):
        if symbol == SYMBOLS[i]:
            return i
    return 0xFF


def radiohead_ask_extract(decoder, bitbuffer, row, payload):
    """Radiohead ASK parser; fills ``payload`` and returns the message length or a negative decode code."""
    length = bitbuffer.bits_per_row[row]
    msg_len = RH_ASK_MAX_MESSAGE_LEN
    rx_bits = bytearray(2)

    # Looking for preamble
    init_pattern = bytes([0x55, 0x55, 0x55, 0x51, 0xcd])
    # The first 0 is ignored by the decoder, so we look only for 28 bits of "01" and not 32.
    # Also "0x1CD" is 0xb38 (RH_ASK_START_SYMBOL) with LSBit first.
    init_pattern_len = 40

    pos = bitbuffer.search(row, 0, init_pattern, init_pattern_len)
    if pos == length:
        decoder.log(2, "radiohead_ask_extract", "preamble not found")
        return DECODE_ABORT_EARLY

    # read "bytes" of 12 bit
    nb_bytes = 0
    pos += init_pattern_len
    while pos < length and nb_bytes < msg_len:
        bitbuffer.extract_bytes(row, pos, rx_bits, 16)
        # ^ we should read 16 bits and not 12, elsewhere last 4bits are ignored
        rx_bits[0] = reverse8(rx_bits[0])
        rx_bits[1] = reverse8(rx_bits[1])
        rx_bits[1] = ((rx_bits[1] & 0x0F) << 2) + (rx_bits[0] >> 6)
        rx_bits[0] &= 0x3F
        hi_nibble = symbol_6to4(rx_bits[0])
        if hi_nibble > 0xF:
            decoder.logf(1, "radiohead_ask_extract", "Error on 6to4 decoding high nibble: %X", rx_bits[0])
            return DECODE_FAIL_SANITY
        lo_nibble = symbol_6to4(rx_bits[1])
        if lo_nibble > 0xF:
            decoder.logf(1, "radiohead_ask_extract", "Error on 6to4 decoding low nibble: %X", rx_bits[1])
            return DECODE_FAIL_SANITY
        byte = hi_nibble << 4 | lo_nibble
        payload[nb_bytes] = byte
        if nb_bytes == 0:
            msg_len = byte
            # abort on invalid message length byte
            if msg_len < 2 or msg_len > RH_ASK_MAX_MESSAGE_LEN:
                break
        nb_bytes += 1
        pos += 12

    # Prevent buffer underflow when calculating CRC
    if msg_len < 2:
        decoder.log(2, "radiohead_ask_extract", "message too short to contain crc")
        return DECODE_ABORT_LENGTH
    # Sanity check on excessive msg len
    if msg_len > RH_ASK_MAX_MESSAGE_LEN:
        decoder.logf(2, "radiohead_ask_extract", "message too long: %d", msg_len)
        return DECODE_ABORT_LENGTH

    # Check CRC
    crc = (payload[msg_len - 1] << 8) | payload[msg_len - 2]
    crc_recompute = ~crc16lsb(payload, msg_len - 2, 0x8408, 0xFFFF) & 0xFFFF
    if crc_recompute != crc:
        decoder.logf(1, "radiohead_ask_extract", "CRC error: %04X != %04X", crc_recompute, crc)
        return DECODE_FAIL_MIC

    return msg_len


@device(key="radiohead_ask", name="Radiohead ASK", modulation=OOK_PULSE_PCM, short_width=500, long_width=500,
        reset_limit=5 * 500, fields=["model", "len", "to", "from", "id", "flags", "payload", "mic"])
def radiohead_ask_callback(decoder, bitbuffer):
    row = 0  # we are considering only first row
    rh_payload = bytearray(RH_ASK_MAX_PAYLOAD_LEN)

    msg_len = radiohead_ask_extract(decoder, bitbuffer, row, rh_payload)
    if msg_len <= 0:
        return msg_len  # pass error code on
    data_len = msg_len - RH_ASK_HEADER_LEN - 3
    if data_len <= 0:
        return DECODE_FAIL_SANITY

    header_to = rh_payload[1]
    header_from = rh_payload[2]
    header_id = rh_payload[3]
    header_flags = rh_payload[4]

    rh_data_payload = [rh_payload[5 + j] for j in range(data_len)]
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "RadioHead-ASK",
        "len", "Data len", DATA_INT, data_len,
        "to", "To", DATA_INT, header_to,
        "from", "From", DATA_INT, header_from,
        "id", "Id", DATA_INT, header_id,
        "flags", "Flags", DATA_INT, header_flags,
        "payload", "Payload", DATA_ARRAY, data_array(DATA_INT, rh_data_payload),
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


@device(key="sensible_living", name="Sensible Living Mini-Plant Moisture Sensor", modulation=OOK_PULSE_PCM,
        short_width=1000, long_width=1000, reset_limit=5 * 1000,
        fields=["model", "house_id", "module_id", "sensor_type", "sensor_count", "alarms", "sensor_value",
                "battery_mV", "mic"])
def sensible_living_callback(decoder, bitbuffer):
    row = 0  # we are considering only first row
    rh_payload = bytearray(RH_ASK_MAX_PAYLOAD_LEN)

    msg_len = radiohead_ask_extract(decoder, bitbuffer, row, rh_payload)
    if msg_len <= 0:
        return msg_len  # pass error code on

    house_id = rh_payload[1]
    module_id = (rh_payload[2] << 8) | rh_payload[3]
    sensor_type = rh_payload[4]
    sensor_count = rh_payload[5]
    alarms = rh_payload[6]
    sensor_value = (rh_payload[7] << 8) | rh_payload[8]
    battery_voltage = (rh_payload[9] << 8) | rh_payload[10]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "SensibleLiving-Moisture",
        "house_id", "House ID", DATA_INT, house_id,
        "module_id", "Module ID", DATA_INT, module_id,
        "sensor_type", "Sensor Type", DATA_INT, sensor_type,
        "sensor_count", "Sensor Count", DATA_INT, sensor_count,
        "alarms", "Alarms", DATA_INT, alarms,
        "sensor_value", "Sensor Value", DATA_INT, sensor_value,
        "battery_mV", "Battery Voltage", DATA_INT, battery_voltage * 10,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
