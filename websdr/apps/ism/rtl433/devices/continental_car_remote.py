"""Continental KR5V2X Car Remote (313 MHz) and the alternate Honda KR5V2X/1X keyfob decoding.

Ported from rtl_433 src/devices/continental_car_remote.c (GPL-2.0-or-later), Copyright (C) 2024 Ethan Halsall.

Rolling code with an unencrypted sequence number: PPPPP IIIIIIII UU bbbb U IIIII EEEEEEEE CC (20 bit preamble
0xf0f06, 32 bit id, button, 24 bit sequence, 32 bit encrypted code, XOR checksum).
"""
from ..bit_util import crc8, s32, xor_bytes
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, FSK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import device

_BUTTON_STR = {0x1: "Lock", 0x3: "Unlock", 0x9: "Trunk Long Press", 0xa: "Trunk/Panic Short Press",
               0xb: "Panic Long Press"}
_HONDA_EVENT = {0x21: "Lock", 0x22: "Unlock", 0x24: "Trunk", 0x27: "Emergency", 0x2d: "RemoteStart"}


@device(key="continental_car_remote", name="Continental KR5V2X Car Remote (-f 313.8M -s 1024k)",
        modulation=FSK_PULSE_MANCHESTER_ZEROBIT, short_width=100, long_width=200, reset_limit=1500,
        fields=["model", "id", "encrypted", "sequence", "button_code", "button_str", "mic"])
def continental_car_remote_decode(decoder, bitbuffer):
    if bitbuffer.bits_per_row[0] < 132:
        return DECODE_ABORT_LENGTH

    pattern = bytes([0xf0, 0xf0, 0x60, 0, 0, 0, 0, 0])
    offset = bitbuffer.search(0, 0, pattern, 20) + 20
    if bitbuffer.bits_per_row[0] - offset < 112:
        return DECODE_ABORT_EARLY

    bytes_ = bytearray(14)
    bitbuffer.extract_bytes(0, offset, bytes_, 112)

    id_ = (bytes_[0] << 24) | (bytes_[1] << 16) | (bytes_[2] << 8) | bytes_[3]
    button = bytes_[5] >> 4
    sequence = (bytes_[6] << 16) | (bytes_[7] << 8) | bytes_[8]
    encrypted = (bytes_[9] << 24) | (bytes_[10] << 16) | (bytes_[11] << 8) | bytes_[12]

    if (id_ == 0 or button == 0 or sequence == 0 or id_ == 0xfffffff or encrypted == 0xfffffff
            or sequence == 0xffffff):
        return DECODE_FAIL_SANITY

    if xor_bytes(bytes_, 14):
        return DECODE_FAIL_MIC

    id_str = "%08X" % id_
    encrypted_str = "%08X" % encrypted
    button_str = _BUTTON_STR.get(button, "?")

    decoder.output_data(data_make(
        "model", "model", DATA_STRING, "Continental-KR5V2X",
        "id", "ID", DATA_STRING, id_str,
        "encrypted", "", DATA_STRING, encrypted_str,
        "sequence", "Sequence", DATA_INT, sequence,
        "button_code", "Button Code", DATA_INT, button,
        "button_str", "Button", DATA_STRING, button_str,
        "mic", "Integrity", DATA_STRING, "CHECKSUM"))
    return 1


@device(key="honda_keyfob", name="Honda Keyfob KR5V2X/1X (-f 433.6M -s 1024k)",
        modulation=FSK_PULSE_MANCHESTER_ZEROBIT, short_width=60, long_width=120, reset_limit=1500,
        fields=["model", "id", "event", "counter", "code", "mic"])
def honda_keyfob_decode(decoder, bitbuffer):
    if bitbuffer.num_rows > 1:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[0] < 150 or bitbuffer.bits_per_row[0] > 184:
        return DECODE_ABORT_LENGTH

    preamble = bytes([0xec, 0x0f, 0x62])  # Honda keyfob manufacturer code
    bit_offset = bitbuffer.search(0, 0, preamble, len(preamble) * 8)
    if bit_offset + 16 + 120 > bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY

    b = bytearray(15)
    # extract 120 bits after the sync, excluding the first two bytes of the manufacturer code
    bitbuffer.extract_bytes(0, bit_offset + 16, b, 120)

    crc = crc8(b, 14, 0x2f, 0x00)  # OpenSafety CRC-8
    if crc != b[14]:
        return DECODE_FAIL_MIC

    device_id = s32((b[2] << 24) | (b[3] << 16) | (b[4] << 8) | b[5])
    device_counter = (b[7] << 16) | (b[8] << 8) | b[9]
    rolling_code = s32((b[10] << 24) | (b[11] << 16) | (b[12] << 8) | b[13])
    event_str = _HONDA_EVENT.get(b[6], "?")

    decoder.output_data(data_make(
        "model", "model", DATA_STRING, "Honda-KR5V2X1X",
        "id", "Device ID", DATA_FORMAT, "%08x", DATA_INT, device_id,
        "event", "Event", DATA_STRING, event_str,
        "counter", "Counter", DATA_FORMAT, "%06x", DATA_INT, device_counter,
        "code", "Code", DATA_FORMAT, "%08x", DATA_INT, rolling_code,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
