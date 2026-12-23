"""SRSmith Pool Light Remote Control, Model SRS-2C-TX.

Ported from rtl_433 src/devices/srsmith_pool_srs_2c_tx.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.
"""
from ..bit_util import crc8, crc16, reverse8
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

# size byte + 7 byte message + two byte crc == 10 bytes
TOTAL_PACKET_SIZE_BYTES = 10
BUTTON_ID_ONE = 0x0d
BUTTON_ID_TWO = 0x1f
BUTTON_ID_S = 0x07
BUTTON_ID_M = 0x0b


@device(key="srsmith_pool_srs_2c_tx", name="SRSmith Pool Light Remote Control SRS-2C-TX (-f 915M)",
        modulation=FSK_PULSE_PCM, short_width=100, long_width=100, reset_limit=4096,
        fields=["model", "mic", "id", "button_press", "button_press_name", "unknown"])
def srsmith_pool_srs_2c_tx_decode(decoder, bitbuffer):
    # part of preamble + sync word
    preamble = bytes([0xaa, 0xd3, 0x91, 0xd3, 0x91])
    preamble_length = len(preamble) * 8

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    # minimum: 120 bits, maximum: 144 bits
    if bitbuffer.bits_per_row[0] < 120 or bitbuffer.bits_per_row[0] > 144:
        return DECODE_ABORT_LENGTH

    start_pos = bitbuffer.search(0, 0, preamble, preamble_length) + preamble_length
    if start_pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY  # preamble/sync missing

    b = bytearray(TOTAL_PACKET_SIZE_BYTES)
    bitbuffer.extract_bytes(0, start_pos, b, TOTAL_PACKET_SIZE_BYTES * 8)
    total_length = bitbuffer.bits_per_row[0]
    sub_packet_length = b[0]

    # sub-packet actually starts at b[1]
    unknown_field = (b[1] << 24) | (b[2] << 16) | (b[3] << 8) | b[4]  # not sure what these four bytes are.

    # get xmitted pin (inverted, reversed, bottom nibble)
    pin_container = b[5]
    inverted_pin_container = ~pin_container & 0xFF
    reversed_pin = reverse8(inverted_pin_container)

    pin_string = "%d%d%d%d" % (1 if reversed_pin & 0x80 else 0, 1 if reversed_pin & 0x40 else 0,
                               1 if reversed_pin & 0x20 else 0, 1 if reversed_pin & 0x10 else 0)

    # button that was pressed
    button_id = b[6]

    if button_id == BUTTON_ID_ONE:
        button_string = "On/Off Channel 1"
    elif button_id == BUTTON_ID_TWO:
        button_string = "On/Off Channel 2"
    elif button_id == BUTTON_ID_S:
        button_string = "Color Sync"
    elif button_id == BUTTON_ID_M:
        button_string = "ON/OFF Control - M"
    else:
        button_string = "Unknown"

    sub_packet_parity = b[7]
    calculated_sub_packet_parity = crc8(b[1:], 6, 1, 1)

    # total CRC-16: this CRC represents the entire packet sent by the modem in the remote
    total_crc = (b[8] << 8) | b[9]
    calculated_total_crc = crc16(b, 8, 0x8005, 0xFFFF)
    decoder.logf(1, "srsmith_pool_srs_2c_tx_decode",
                 "total_length: %d, sub_packet_length: %d, sub_packet_parity: %x, calculated_sub_packet_parity: %x, "
                 "total_crc: %04x, calculated_total_crc: %04x, button_id: %x, button_string: %s, pin_string: %s",
                 total_length, sub_packet_length, sub_packet_parity, calculated_sub_packet_parity, total_crc,
                 calculated_total_crc, button_id, button_string, pin_string)

    if total_crc != calculated_total_crc:
        return DECODE_FAIL_MIC

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "SRSmith-SRS2CTX",
        "id", "Id", DATA_INT, reversed_pin,  # technically peoples pins should be different on each remote
        "button_press", "Pushed Button ID", DATA_FORMAT, "%02x", DATA_INT, button_id,
        "button_press_name", "Pushed Button String", DATA_STRING, button_string,
        "unknown", "Unknown", DATA_FORMAT, "%08x", DATA_INT, unknown_field,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
