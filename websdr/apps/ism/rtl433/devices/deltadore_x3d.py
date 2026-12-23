"""Decoder for DeltaDore X3D devices.

Ported from rtl_433 src/devices/deltadore_x3d.c (GPL-2.0-or-later), Copyright (C) 2021 Sven Fabricius.

FSK PCM, 868.95 MHz, 25 us bit time, preamble 0xaaaa + sync word 0x8169967e, CCITT whitened frame, CRC16 (0x1021).
Raw capture spec: -X 'n=DeltaDore,m=FSK_PCM,s=25,l=25,r=800,preamble=aa8169967e'
"""
from ..bit_util import ccitt_whitening, crc16, f32, s16
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_dbl, data_hex, data_int, data_make, data_str
from ..registry import device

DELTADORE_X3D_MSGTYPE_SENSOR = 0x00
DELTADORE_X3D_MSGTYPE_STANDARD = 0x01
DELTADORE_X3D_MSGTYPE_PAIRING = 0x02
DELTADORE_X3D_MSGTYPE_BEACON = 0x03
DELTADORE_X3D_HEADER_LENGTH_MASK = 0x1f
DELTADORE_X3D_HEADER_FLAGS_MASK = 0xe0
DELTADORE_X3D_HEADER_FLAG_NO_PAYLOAD = 0x20
DELTADORE_X3D_HEADER_FLAG3_EMPTY_BYTE = 0x01
DELTADORE_X3D_HEADER_FLAG3_TEMP = 0x08
DELTADORE_X3D_HEADER_FLAG2_WND_CLOSED = 0x01
DELTADORE_X3D_HEADER_FLAG2_WND_OPENED = 0x41
DELTADORE_X3D_HEADER_TEMP_INDOOR = 0x00
DELTADORE_X3D_HEADER_TEMP_OUTDOOR = 0x01
DELTADORE_X3D_MAX_PKT_LEN = 64
DELTADORE_X3D_STANDARD_PAYLOAD_LEN = 12


class _Header:
    """``struct deltadore_x3d_message_header`` (all fields zero initialised)."""

    def __init__(self):
        self.number = 0
        self.type = 0
        self.header_len = 0
        self.header_flags = 0
        self.device_id = 0
        self.network = 0
        self.unknown_header_flags1 = 0
        self.unknown_header_flags2 = 0
        self.unknown_header_flags3 = 0
        self.temp_type = 0
        self.temperature = 0
        self.message_id = 0
        self.header_check = 0


class _Payload:
    """``struct deltadore_x3d_message_payload``."""

    def __init__(self):
        self.retry = 0
        self.transfer = 0
        self.transfer_ack = 0
        self.target = 0
        self.action = 0
        self.register_high = 0
        self.register_low = 0
        self.target_ack = 0


def _le_u16(buf, pos):
    return buf[pos] | (buf[pos + 1] << 8), pos + 2


def _be_u16(buf, pos):
    return (buf[pos] << 8) | buf[pos + 1], pos + 2


def deltadore_x3d_parse_message_header(buf, pos, out):
    """Parse the header of ``buf`` starting at ``pos``; returns the number of bytes read."""
    bytes_read = 14
    out.number = buf[pos]
    pos += 1
    out.type = buf[pos]
    pos += 1
    out.header_len = buf[pos] & DELTADORE_X3D_HEADER_LENGTH_MASK
    out.header_flags = buf[pos] & DELTADORE_X3D_HEADER_FLAGS_MASK
    pos += 1
    out.device_id = buf[pos] | (buf[pos + 1] << 8) | (buf[pos + 2] << 16)
    pos += 3
    out.network = buf[pos]
    pos += 1
    out.unknown_header_flags1 = buf[pos]
    pos += 1
    out.unknown_header_flags2 = buf[pos]
    pos += 1
    out.unknown_header_flags3 = buf[pos]
    pos += 1
    if out.unknown_header_flags3 == DELTADORE_X3D_HEADER_FLAG3_EMPTY_BYTE:
        pos += 1
        bytes_read += 1
    elif out.unknown_header_flags3 == DELTADORE_X3D_HEADER_FLAG3_TEMP:
        out.temp_type = buf[pos]
        pos += 1
        raw, pos = _le_u16(buf, pos)
        out.temperature = s16(raw)
        bytes_read += 3
    out.message_id, pos = _le_u16(buf, pos)
    raw, pos = _be_u16(buf, pos)
    out.header_check = s16(raw)
    return bytes_read


def deltadore_x3d_parse_message_payload(buf, pos, out):
    out.retry = buf[pos]
    pos += 1
    out.transfer, pos = _le_u16(buf, pos)
    out.transfer_ack, pos = _le_u16(buf, pos)
    out.target, pos = _le_u16(buf, pos)
    out.action = buf[pos]
    pos += 1
    out.register_high = buf[pos]
    pos += 1
    out.register_low = buf[pos]
    pos += 1
    out.target_ack, pos = _le_u16(buf, pos)
    return DELTADORE_X3D_STANDARD_PAYLOAD_LEN


@device(key="deltadore_x3d", name="DeltaDore X3D devices", modulation=FSK_PULSE_PCM, short_width=25,
        long_width=25, reset_limit=800,
        fields=["model", "id", "network", "subtype", "msg_id", "msg_no", "temperature_C", "temperature_type",
                "wnd_stat", "retry", "transfer", "transfer_ack", "target", "action", "register_high",
                "register_low", "target_ack", "raw_msg", "mic"])
def deltadore_x3d_decode(decoder, bitbuffer):
    preamble = bytes([0xaa, 0xaa,  # preamble
                      0x81, 0x69, 0x96, 0x7e])  # sync word

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY
    row = 0

    # Validate message and reject it as fast as possible : check for preamble
    start_pos = bitbuffer.search(row, 0, preamble, len(preamble) * 8)
    if start_pos >= bitbuffer.bits_per_row[row]:
        return DECODE_ABORT_EARLY  # no preamble detected
    # start after preamble
    start_pos += len(preamble) * 8

    # check min length
    if bitbuffer.bits_per_row[row] < 10 * 8:  # preamble(4) + sync(4) + len(1) + data(1)
        return DECODE_ABORT_LENGTH

    # read length byte in advance
    len_b = bytearray(1)
    bitbuffer.extract_bytes(row, start_pos, len_b, 8)
    # dewhite length
    ccitt_whitening(len_b, 1)
    len_ = len_b[0]
    if len_ < 2 or len_ > DELTADORE_X3D_MAX_PKT_LEN:
        decoder.logf(1, "deltadore_x3d_decode", "invalid packet length (%u bytes), dropping it\n", len_)
        return DECODE_ABORT_LENGTH

    frame = bytearray(65)
    # Get whole frame (len includes the length byte)
    bitbuffer.extract_bytes(row, start_pos, frame, len_ * 8)
    # dewhite the data
    ccitt_whitening(frame, len_)
    decoder.log_bitrow(2, "deltadore_x3d_decode", frame, len_ * 8, "frame data")

    crc = crc16(frame, len_ - 2, 0x1021, 0x0000)
    actual_crc = (frame[len_ - 2] << 8 | frame[len_ - 1])
    if actual_crc != crc:
        decoder.logf(1, "deltadore_x3d_decode", "CRC invalid %04x != %04x\n", actual_crc, crc)
        return DECODE_FAIL_MIC

    head = _Header()
    bytes_read = 2  # step over length and FF field
    bytes_read += deltadore_x3d_parse_message_header(frame, bytes_read, head)

    if (head.type == DELTADORE_X3D_MSGTYPE_STANDARD
            and not (head.header_flags & DELTADORE_X3D_HEADER_FLAG_NO_PAYLOAD)
            and len_ < bytes_read + DELTADORE_X3D_STANDARD_PAYLOAD_LEN + 2):
        decoder.logf(1, "deltadore_x3d_decode", "standard message payload truncated\n")
        return DECODE_ABORT_LENGTH

    class_ = {DELTADORE_X3D_MSGTYPE_SENSOR: "Sensor", DELTADORE_X3D_MSGTYPE_STANDARD: "Standard",
              DELTADORE_X3D_MSGTYPE_PAIRING: "Pairing", DELTADORE_X3D_MSGTYPE_BEACON: "Beacon"}.get(head.type,
                                                                                                    "Unknown")
    wnd_stat = {DELTADORE_X3D_HEADER_FLAG2_WND_CLOSED: "Closed",
                DELTADORE_X3D_HEADER_FLAG2_WND_OPENED: "Opened"}.get(head.unknown_header_flags2, "")
    temp_type = {DELTADORE_X3D_HEADER_TEMP_INDOOR: "indoor",
                 DELTADORE_X3D_HEADER_TEMP_OUTDOOR: "outdoor"}.get(head.temp_type, "")

    data = data_make(
        "model", "", DATA_STRING, "DeltaDore-X3D",
        "id", "", DATA_INT, head.device_id,
        "network", "Net", DATA_INT, head.network,
        "subtype", "Class", DATA_FORMAT, "%s", DATA_STRING, class_,
        "msg_id", "Message Id", DATA_INT, head.message_id,
        "msg_no", "Message No.", DATA_INT, head.number,
        "mic", "Integrity", DATA_STRING, "CRC",
        None)

    # message from thermostate
    if head.unknown_header_flags3 == DELTADORE_X3D_HEADER_FLAG3_TEMP:
        temperature = f32(head.temperature / f32(100.0))
        data = data_dbl(data, "temperature_C", "Temperature", "%.1f C", temperature)
        data = data_str(data, "temperature_type", "Temp Type", None, temp_type)

    if head.header_flags & DELTADORE_X3D_HEADER_FLAG_NO_PAYLOAD:
        # Window stat from window sensor
        if len(wnd_stat) > 0:
            data = data_str(data, "wnd_stat", "Window Status", None, wnd_stat)
    elif head.type == DELTADORE_X3D_MSGTYPE_STANDARD:
        body = _Payload()
        pos = bytes_read
        bytes_read += deltadore_x3d_parse_message_payload(frame, pos, body)

        data = data_int(data, "retry", "Retry", None, body.retry)
        data = data_int(data, "transfer", "Transfer", None, body.transfer)
        data = data_int(data, "transfer_ack", "Transfer Ack", None, body.transfer_ack)
        data = data_int(data, "target", "Target", None, body.target)
        data = data_int(data, "target_ack", "Target Ack", None, body.target_ack)
        data = data_int(data, "action", "Action", None, body.action)
        data = data_int(data, "register_high", "Reg High", None, body.register_high)
        data = data_int(data, "register_low", "Reg Low", None, body.register_low)
        data = data_hex(data, "raw_msg", "Raw Register Data", None, frame[bytes_read:], len_ - bytes_read - 2)

    decoder.output_data(data)
    return 1
