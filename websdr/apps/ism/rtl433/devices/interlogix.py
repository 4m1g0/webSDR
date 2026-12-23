"""Interlogix/GE/UTC Wireless Device Decoder.

Ported from rtl_433 src/devices/interlogix.c (GPL-2.0-or-later), Copyright (C) 2017 Brent Bailey <bailey.brent@gmail.com>.

Also tested with ELK-319DWM module as well as a Alula RE101 319.5MHz sensor (both short preamble).
Frequency: 319.5 MHz. Decoding done per us patent #5761206: 20 bit sensor id, 4 bit device type, 3 bit trigger count,
low battery bit, five latch/debounce pairs, two parity bits, modulus 8 count of ones.
GE/Interlogix keyfobs send the button states in the three trigger count bits (bit 40-42).
"""
from ..bit_util import reverse8
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device

INTERLOGIX_MSG_BIT_LEN = 46

_DEVICE_TYPES = {0xa: "contact", 0xf: "keyfob", 0x4: "motion", 0x6: "heat", 0x9: "glass", 0xd: "glass",
                 0xe: "freeze", 0x2: "smoke", 0x3: "panic"}


@device(key="interlogix", name="Interlogix GE UTC Security Devices", modulation=OOK_PULSE_PPM, short_width=122,
        long_width=244, reset_limit=500,
        fields=["model", "subtype", "id", "raw_message", "battery_ok", "switch1", "switch2", "switch3", "switch4",
                "switch5"])
def interlogix_decode(decoder, bitbuffer):
    # only searching for 0000 0001 (bottom 8 bits of the 13 bits preamble)
    preamble_pattern = bytes([0x01])  # 8 bits
    row = 0
    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    # Check if the message length is between the length seen in test files (57) and the 64 bits
    if bitbuffer.bits_per_row[0] < 57 or bitbuffer.bits_per_row[0] > 64:
        return DECODE_ABORT_LENGTH
    # search for preamble and exit if not found
    bit_offset = bitbuffer.search(row, 0, preamble_pattern, 8)
    if bit_offset == bitbuffer.bits_per_row[row]:
        decoder.logf(2, "interlogix_decode", "Preamble not found, bit_offset: %u", bit_offset)
        return DECODE_FAIL_SANITY
    # set message starting position (just past preamble and sync bit)
    bit_offset += 8
    message = bytearray((INTERLOGIX_MSG_BIT_LEN + 7) // 8)
    bitbuffer.extract_bytes(row, bit_offset, message, INTERLOGIX_MSG_BIT_LEN)
    # reduce false positives, abort if id or code looks wrong
    if message[0] == 0x00 and message[1] == 0x00 and message[2] == 0x00:
        return DECODE_FAIL_SANITY
    if message[0] == 0xff and message[1] == 0xff and message[2] == 0xff:
        return DECODE_FAIL_SANITY
    if message[3] == 0x00 and message[4] == 0x00 and message[5] == 0x00:
        return DECODE_FAIL_SANITY
    if message[3] == 0xff and message[4] == 0xff and message[5] == 0xff:
        return DECODE_FAIL_SANITY
    # parity check: even data bits from message[0 .. 40] and odd data bits from message[1 .. 41]
    parity = message[0] ^ message[1] ^ message[2] ^ message[3] ^ message[4]  # parity as byte
    parity = (parity >> 4) ^ (parity & 0xF)  # fold to nibble
    parity = (parity >> 2) ^ (parity & 0x3)  # fold to 2 bits
    parity ^= message[5] >> 6  # add check bits
    parity_error = parity ^ 0x3  # both parities are odd, i.e. 1 on success
    if parity_error:
        decoder.logf(1, "interlogix_decode", "Parity check failed (%d %d)", parity >> 1, parity & 1)
        return DECODE_FAIL_MIC
    type_id = reverse8(message[2]) >> 4
    device_type = _DEVICE_TYPES.get(type_id, "unknown")
    # The 2-bit parity check is weak: reject device types outside the documented enum.
    if device_type == "unknown":
        decoder.logf(2, "interlogix_decode", "implausible device type: %01x", type_id)
        return DECODE_FAIL_SANITY
    device_serial = "%02x%02x%02x" % (reverse8(message[2]), reverse8(message[1]), reverse8(message[0]))
    raw_message = "%02x%02x%02x" % (message[3], message[4], message[5])
    # keyfob logic. see protocol description addendum for protocol exceptions
    if type_id == 0xf:
        low_battery = 0
        f1 = "CLOSED" if (message[3] & 0xe) == 0x4 else "OPEN"
        f2 = "CLOSED" if (message[3] & 0xe) == 0x8 else "OPEN"
        f3 = "CLOSED" if (message[3] & 0xe) == 0xc else "OPEN"
        f4 = "CLOSED" if (message[3] & 0xe) == 0x2 else "OPEN"
        f5 = "CLOSED" if (message[3] & 0xe) == 0xa else "OPEN"
    else:
        low_battery = 1 if (message[3] & 0x10) else 0
        f1 = "OPEN" if (message[3] & 0x04) else "CLOSED"
        f2 = "OPEN" if (message[3] & 0x01) else "CLOSED"
        f3 = "OPEN" if (message[4] & 0x40) else "CLOSED"
        f4 = "OPEN" if (message[4] & 0x10) else "CLOSED"
        f5 = "OPEN" if (message[4] & 0x04) else "CLOSED"
    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Interlogix-Security",
        "subtype", "Device Type", DATA_STRING, device_type,
        "id", "ID", DATA_STRING, device_serial,
        "battery_ok", "Battery", DATA_INT, int(not low_battery),
        "switch1", "Switch1 State", DATA_STRING, f1,
        "switch2", "Switch2 State", DATA_STRING, f2,
        "switch3", "Switch3 State", DATA_STRING, f3,
        "switch4", "Switch4 State", DATA_STRING, f4,
        "switch5", "Switch5 State", DATA_STRING, f5,
        "raw_message", "Raw Message", DATA_STRING, raw_message))
    return 1
