"""Insteon RF decoder.

Ported from rtl_433 src/devices/insteon.c (GPL-2.0-or-later), Copyright (C) 2020 Peter Shipley.

The Insteon RF protocol is a series of 28 bit packets containing one byte of data. Each byte is encoded as '11'
followed by a 5 bit index (manchester encoded) and an 8 bit byte (manchester encoded), LSB first. The first byte is
transmitted with index 31, the following bytes with a decrementing index. 915 MHz, FSK.
Printed packet format: flag : to_address : from_address : command_data crc, e.g. `43 : 226B3F : 2B7811 : 13 01  35`.
"""
from ..bit_util import reverse8
from ..bitbuffer import BitBuffer
from ..constants import (DATA_ARRAY, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_array, data_make
from ..registry import device

# 1100111010101010
insteon_preamble = bytes([0xCE, 0xAA])
INSTEON_PACKET_MIN = 10
INSTEON_PACKET_MAX = 13
INSTEON_PACKET_MIN_EXT = 23
INSTEON_PACKET_MAX_EXT = 32
INSTEON_BITLEN_MIN = (INSTEON_PACKET_MIN * 28) + len(insteon_preamble)
INSTEON_PREAMBLE_LEN = 16

_MESSAGE_TEXT = ["Direct Message", "ACK of Direct Message", "Group Cleanup Direct Message",
                 "ACK of Group Cleanup Direct Message", "Broadcast Message", "NAK of Direct Message",
                 "Group Broadcast Message", "NAK of Group Cleanup Direct Message"]


def gen_ext_crc(dat):
    """Checksum of an extended packet: ((Not(sum of cmd1..d13)) + 1) and 255."""
    r = 0
    for i in range(7, 22):
        r = (r + dat[i]) & 0xFF
    r = ~r & 0xFF
    r = (r + 1) & 0xFF
    return r


def gen_crc(dat):
    """Checksum of a normal packet."""
    r = 0
    for i in range(9):
        r ^= dat[i]
        r ^= (((r ^ (r << 1)) & 0x0F) << 4)
    return r & 0xFF


def parse_insteon_pkt(decoder, bits, row, start_pos):
    results = bytearray(35)
    results_len = 0
    # move past preamble
    start_pos += 7
    i_bits = BitBuffer()
    d_bits = BitBuffer()
    next_pos = bits.manchester_decode(row, start_pos, i_bits, 5)
    pkt_i = reverse8(i_bits.bb[0][0])
    next_pos = bits.manchester_decode(row, next_pos, d_bits, 8)
    pkt_d = reverse8(d_bits.bb[0][0])
    results[results_len] = pkt_d
    results_len += 1
    if pkt_i != 31:  # should always be 31 (0b11111) in first block of packet
        return DECODE_ABORT_EARLY
    tmp = bytearray(2)
    bits.extract_bytes(row, start_pos + 26, tmp, 2)
    # Check for packet delimiter marker bits: there should be two high bits '11' between packets
    if tmp[0] != 0xc0:
        return DECODE_FAIL_SANITY
    extended = 0
    max_pkt_len = INSTEON_PACKET_MAX
    min_pkt_len = INSTEON_PACKET_MIN
    if results[0] & 0x10:
        extended = 1
        max_pkt_len = INSTEON_PACKET_MAX_EXT
        min_pkt_len = INSTEON_PACKET_MIN_EXT
    decoder.logf(1, "parse_insteon_pkt", "start_pos %u row_length %hu =  %u", start_pos, bits.bits_per_row[row],
                 bits.bits_per_row[row] - start_pos)
    # The data is contained in 26 bit blocks of manchester: 5 bit of packet index and 8 bits of data
    prev_i = 33
    for j in range(1, max_pkt_len):
        start_pos += 28
        i_bits.clear()
        d_bits.clear()
        next_pos = bits.manchester_decode(row, start_pos, i_bits, 5)
        next_pos = bits.manchester_decode(row, next_pos, d_bits, 8)
        y = next_pos - start_pos
        if y != 26:
            decoder.logf(1, "parse_insteon_pkt", "stop %u != 26", y)
            break
        pkt_i = reverse8(i_bits.bb[0][0])
        pkt_d = reverse8(d_bits.bb[0][0])
        results[results_len] = pkt_d
        results_len += 1
        # packet index should decrement
        if pkt_i < prev_i:
            prev_i = pkt_i
        else:
            return DECODE_ABORT_EARLY
    if results_len < min_pkt_len:
        decoder.logf(2, "parse_insteon_pkt", "fail: short packet %d < 9", results_len)
        return 0
    crc_val = gen_ext_crc(results) if extended else gen_crc(results)
    if results[min_pkt_len - 1] != crc_val:
        decoder.logf(2, "parse_insteon_pkt", "fail: bad CRC %02X != %02X %s", results[min_pkt_len], crc_val,
                     "extended" if extended else "")
        return DECODE_FAIL_MIC
    pkt_to_addr = "%02X%02X%02X" % (results[3], results[2], results[1])
    pkt_from_addr = "%02X%02X%02X" % (results[6], results[5], results[4])
    cmd_str = ""
    cmd_array = []
    for j in range(7, min_pkt_len - 1):
        cmd_str += "%02X " % results[j]
        cmd_array.append(results[j])
    payload = "".join("%02X" % results[j] for j in range(results_len))
    pkt_formatted = "%02X : %s : %s : %s %02X" % (results[0], pkt_to_addr, pkt_from_addr, cmd_str,
                                                  results[min_pkt_len - 1])
    hopsmax = results[0] & 0x03
    hopsleft = (results[0] >> 2) & 0x03
    pkt_type = (results[0] >> 5) & 0x07
    pkt_type_str = _MESSAGE_TEXT[pkt_type]
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Insteon",
        "from_id", "From_Addr", DATA_STRING, pkt_from_addr,
        "to_id", "To_Addr", DATA_STRING, pkt_to_addr,
        "msg_type", "Message_Type", DATA_INT, pkt_type,
        "msg_str", "Message_Str", DATA_STRING, pkt_type_str,
        "extended", "Extended", DATA_INT, extended,
        "hopsmax", "Hops_Max", DATA_INT, hopsmax,
        "hopsleft", "Hops_Left", DATA_INT, hopsleft,
        "formatted", "Packet", DATA_STRING, pkt_formatted,
        "mic", "Integrity", DATA_STRING, "CRC",
        "payload", "Payload", DATA_STRING, payload,
        "cmd_dat", "CMD_Data", DATA_ARRAY, data_array(DATA_INT, cmd_array)))
    return 1  # message successfully decoded


@device(key="insteon", name="Insteon", modulation=FSK_PULSE_PCM, short_width=110, long_width=110, gap_limit=500,
        tolerance=15, reset_limit=1000,
        fields=["model", "from_id", "to_id", "msg_type", "msg_type_str", "extended", "hops_max", "hops_left",
                "formatted", "mic", "payload", "cmd_dat", "msg_str", "hopsmax", "hopsleft"])
def insteon_callback(decoder, bitbuffer):
    ret_value = 0
    fail_value = 0
    decoder.logf(2, "insteon_callback", "new buffer %hu rows", bitbuffer.num_rows)
    bitbuffer.invert()
    # loop over all rows and look for preamble
    for row in range(bitbuffer.num_rows):
        bit_index = 0
        # Validate message and reject it as fast as possible : check for preamble
        if bitbuffer.bits_per_row[row] < INSTEON_BITLEN_MIN:
            fail_value = DECODE_ABORT_LENGTH
            continue
        while True:
            search_index = bit_index
            if (bitbuffer.bits_per_row[row] - bit_index) < INSTEON_BITLEN_MIN:
                break
            search_index = bitbuffer.search(row, search_index, insteon_preamble, INSTEON_PREAMBLE_LEN)
            if search_index >= bitbuffer.bits_per_row[row]:
                if bit_index == 0:
                    decoder.logf(2, "insteon_callback", "insteon_preamble not found %u %u %d", search_index,
                                 bit_index, bitbuffer.bits_per_row[row])
                break
            ret = parse_insteon_pkt(decoder, bitbuffer, row, search_index)
            if ret > 0:  # preamble good, decode good
                ret_value += ret
                bit_index = search_index + INSTEON_BITLEN_MIN  # move a full packet length
            else:  # preamble good, decode fail
                if ret < 0:
                    fail_value = ret
                bit_index = search_index + INSTEON_PREAMBLE_LEN  # move to next preamble
    if ret_value > 0:
        return 1
    return fail_value
