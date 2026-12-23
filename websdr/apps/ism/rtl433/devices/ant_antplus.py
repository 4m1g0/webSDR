"""ANT and ANT+ decoder (2.4 GHz, GFSK 1 Mbps; needs a sample rate of 4 Msps or more, disabled by default).

Ported from rtl_433 src/devices/ant_antplus.c (GPL-2.0-or-later), Copyright (C) 2022 Roberto Cazzaro.

The payload is 18 bytes long: ``PNNDDTXLPPPPPPPPCC`` (preamble 0x55 or 0xAA depending on the first bit of the next
byte, network key LSB first (ANT+ uses 0xc5a6), 16 bit device number, transmission type, length, 8 byte payload,
CRC-16/CCITT-FALSE).
"""
from ..bit_util import crc16
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


@device(key="ant_antplus", name="ANT and ANT+ devices", modulation=FSK_PULSE_PCM, short_width=1, long_width=1,
        sync_width=8, gap_limit=500, reset_limit=500,
        disabled=1,  # disabled by default, because of higher than default sampling requirements (s = 4M)
        fields=["model", "network", "channel", "id", "device_type", "tx_type", "payload", "mic"])
def ant_antplus_decode(decoder, bitbuffer):
    preamble = bytes([0xAA])
    b = bytearray(17)  # aligned packet data for both preambles/offsets
    antplus_flag = 0

    # validate buffer: ANT messages are shorter than 150 us, i.e. ~140 bits at 1Mbps
    if bitbuffer.bits_per_row[0] < 120 or bitbuffer.bits_per_row[0] > 200:
        return DECODE_ABORT_LENGTH

    # find a data package and extract data buffer
    bit_offset = bitbuffer.search(0, 0, preamble, len(preamble) * 8) + len(preamble) * 8
    if bit_offset + len(b) * 8 > bitbuffer.bits_per_row[0]:  # did not find a big enough package
        return DECODE_ABORT_LENGTH

    # the best way to know which preamble is used, is to verify which one has a valid CRC
    bitbuffer.extract_bytes(0, bit_offset, b, len(b) * 8)  # assume preamble is aa
    # if the two crc bytes b[15] and b[16] are included in the crc calculation, a valid packet returns 0
    if crc16(b, 17, 0x1021, 0xffff) != 0:  # no, preamble is not aa
        bitbuffer.extract_bytes(0, bit_offset + 1, b, len(b) * 8)  # shift one bit right for 55 preamble
        if crc16(b, 17, 0x1021, 0xffff) != 0:  # nope, not preamble = 55 either, invalid packet, abort
            return DECODE_FAIL_MIC

    net_key = (b[1] << 8) | b[0]  # undocumented, assume it's LSB first, as the device id
    id_ = (b[3] << 8) | b[2]  # id is always LSB first
    device_type = b[4]
    tx_type = b[5]

    # display ANT and ANT+ payload in the same format used by ANT tools
    payload = "%02x %02x %02x %02x %02x %02x %02x %02x" % (b[7], b[8], b[9], b[10], b[11], b[12], b[13], b[14])

    # display ANT or ANT+ depending on the network key used.
    if net_key == 0xc5a6:
        antplus_flag = 1

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Garmin-ANT",
        "network", "Network", DATA_COND, antplus_flag == 1, DATA_STRING, "ANT+",
        "network", "Network", DATA_COND, antplus_flag == 0, DATA_STRING, "ANT",
        "channel", "Net key", DATA_FORMAT, "0x%04x", DATA_INT, net_key,
        "id", "Device #", DATA_FORMAT, "0x%04x", DATA_INT, id_,
        "device_type", "Device type", DATA_INT, device_type,
        "tx_type", "TX type", DATA_INT, tx_type,
        "payload", "Payload", DATA_STRING, payload,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
