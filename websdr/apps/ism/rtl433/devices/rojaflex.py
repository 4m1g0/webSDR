"""RojaFlex shutter and remote devices.

Ported from rtl_433 src/devices/rojaflex.c (GPL-2.0-or-later), Copyright (c) 2021 Sebastian Hofmann
<sebastian.hofmann+rtl433@posteo.de>.

433.92 MHz FSK_PCM. Data layout: 0xaaaaaaaa d391d391 SS KKKKKK ?CDDDD TTTT CCCC (preamble, sync word, size, 3 byte
id, data, tokens, optional CRC-16/CMS). The signal-cloner debug code of the C file (disabled by compile-time constants)
is not ported.
"""
from ..bit_util import crc16
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

# Message defines
DATAFRAME_BITCOUNT_INCL_CRC = 88
DATAFRAME_BYTECOUNT_INCL_CRC = 11  # Including CRC but no preamble
LENGTH_OFFSET = 0
ID_OFFSET = 1  # HomeID which I assume is static for one Remote Device
CHANNEL_OFFSET = 4  # Mask 0x0F
COMMAND_ID_OFFSET = 5
COMMAND_VALUE_OFFSET = 6
MESSAGE_TOKEN_OFFSET = 7
MESSAGE_CRC_OFFSET = 9
MESSAGE_CRC_BITCOUNT = 16

DEVICE_TYPE_UNKNOWN = 0x0
DEVICE_TYPE_SHUTTER = 0x5
DEVICE_TYPE_REMOTE = 0xa
DEVICE_TYPE_BRIDGE = 0xb

COMMAND_NAMES = {
    0x0a: "Stop",
    0x1a: "Up",
    0x8a: "Down",
    0x9a: "Save/Unsave position",
    0xda: "Go saved position",
    0xea: "Request Status",
    0x85: "Pos. Status 0%",
    0x95: "Pos. Status 20%",
    0xA5: "Pos. Status 40%",
    0xB5: "Pos. Status 60%",
    0xC5: "Pos. Status 80%",
    0xD5: "Pos. Status 100%",
}


@device(key="rojaflex", name="RojaFlex shutter and remote devices", modulation=FSK_PULSE_PCM, short_width=100,
        long_width=100, reset_limit=102400, sync_width=0,
        fields=["model", "id", "channel", "token", "cmd_id", "cmd_name", "cmd_value", "mic"])
def rojaflex_decode(decoder, bitbuffer):
    message_preamble = bytes([0xaa, 0xaa,  # preamble
                              0xd3, 0x91, 0xd3, 0x91])  # sync word

    msg = bytearray(DATAFRAME_BYTECOUNT_INCL_CRC)

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    row = 0
    # Validate message and reject it as fast as possible: check for preamble
    start_pos = bitbuffer.search(row, 0, message_preamble, len(message_preamble) * 8)

    if start_pos < bitbuffer.bits_per_row[row]:
        # bitcount of the message after the preamble (uint8_t)
        dataframe_bitcount = (bitbuffer.bits_per_row[row] - start_pos - len(message_preamble) * 8) & 0xFE
    else:
        return DECODE_ABORT_EARLY  # no preamble detected

    if (dataframe_bitcount < DATAFRAME_BITCOUNT_INCL_CRC - MESSAGE_CRC_BITCOUNT
            or dataframe_bitcount > DATAFRAME_BITCOUNT_INCL_CRC):
        return DECODE_ABORT_LENGTH  # check min and max length

    # Extract raw line
    bitbuffer.extract_bytes(row, start_pos + len(message_preamble) * 8, msg, dataframe_bitcount)
    decoder.log_bitrow(2, "rojaflex_decode", msg, dataframe_bitcount, "frame data")

    # Check CRC if available
    if dataframe_bitcount == DATAFRAME_BITCOUNT_INCL_CRC:
        crc_message = (msg[MESSAGE_CRC_OFFSET] << 8 | msg[MESSAGE_CRC_OFFSET + 1])
        crc_calc = crc16(msg[LENGTH_OFFSET:], 9, 0x8005, 0xffff)  # "CRC-16/CMS"

        if crc_message != crc_calc:
            decoder.logf(1, "rojaflex_decode", "CRC invalid message:%04x != calc:%04x", crc_message, crc_calc)
            return DECODE_FAIL_MIC

    # Data output
    has_crc = dataframe_bitcount == DATAFRAME_BITCOUNT_INCL_CRC
    id_ = ((msg[ID_OFFSET] << 20) | (msg[ID_OFFSET + 1] << 12) | (msg[ID_OFFSET + 2] << 4)
           | (msg[ID_OFFSET + 3] >> 4))
    token = (msg[MESSAGE_TOKEN_OFFSET] << 8) | msg[MESSAGE_TOKEN_OFFSET + 1]

    device_type = DEVICE_TYPE_UNKNOWN
    if (msg[COMMAND_ID_OFFSET] & 0xF) == 0x5:
        device_type = DEVICE_TYPE_SHUTTER
    elif (msg[COMMAND_ID_OFFSET] & 0xF) == 0xa:
        # RojaFlex Bridge clones a remote signal but does not send a CRC, so a real remote or a bridge
        # can be told apart by the message length.
        device_type = DEVICE_TYPE_REMOTE if has_crc else DEVICE_TYPE_BRIDGE

    cmd_str = COMMAND_NAMES.get(msg[COMMAND_ID_OFFSET], "unknown")

    decoder.output_data(data_make(
        "model", "Model", DATA_COND, device_type == DEVICE_TYPE_UNKNOWN, DATA_STRING, "RojaFlex-Other",
        "model", "Model", DATA_COND, device_type == DEVICE_TYPE_SHUTTER, DATA_STRING, "RojaFlex-Shutter",
        "model", "Model", DATA_COND, device_type == DEVICE_TYPE_REMOTE, DATA_STRING, "RojaFlex-Remote",
        "model", "Model", DATA_COND, device_type == DEVICE_TYPE_BRIDGE, DATA_STRING, "RojaFlex-Bridge",
        "id", "ID", DATA_FORMAT, "%07x", DATA_INT, id_,
        "channel", "Channel", DATA_INT, msg[CHANNEL_OFFSET] & 0xF,
        "token", "Msg Token", DATA_FORMAT, "%04x", DATA_INT, token,
        "cmd_id", "Value", DATA_FORMAT, "%02x", DATA_INT, msg[COMMAND_ID_OFFSET],
        "cmd_name", "Command", DATA_STRING, cmd_str,
        "cmd_value", "Value", DATA_INT, msg[COMMAND_VALUE_OFFSET],
        "mic", "Integrity", DATA_COND, has_crc, DATA_STRING, "CRC"))
    return 1
