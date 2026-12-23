"""DirecTV RC66RX Remote Control decoder.

Ported from rtl_433 src/devices/directv.c (GPL-2.0-or-later), Copyright (C) 2019 Karl Lohner.

FSK PCM, 600 us symbols; the message is differential PWM coded (1 symbol = 0, 2 symbols = 1, 3+ = sync).
Flex spec to get the row symbols: -X n=DirecTV,m=FSK_PCM,s=600,l=600,g=30000,r=80000
"""
from ..bit_util import u8, u32
from ..bitbuffer import bitrow_get_bit
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

ROW_BITLEN_MIN = 44  # The shortest possible fragment that can possibly decode successfully
ROW_BITLEN_MAX = 99  # But even with a LONG SYNC and large MESSAGE value, won't be larger than this
ROW_SYNC_SHORT_LEN = 5  # A SYNC longer than this will be considered a LONG SYNC
DTV_BITLEN_MAX = 40  # Valid decoded data for this device will be exactly 40 bits in length

# Provide a lookup between button ID codes and their names based on observations
DTV_BUTTON_LABEL = {
    0x01: "1", 0x02: "2", 0x03: "3", 0x04: "4", 0x05: "5", 0x06: "6", 0x07: "7", 0x08: "8", 0x09: "9",
    0x0D: "CH UP", 0x0E: "CH DOWN", 0x0F: "CH PREV", 0x10: "PWR", 0x11: "0", 0x12: "DASH", 0x13: "ENTER",
    0x14: "DASH REPEAT", 0x15: "ENTER REPEAT",
    0x20: "MENU", 0x21: "UP", 0x22: "DOWN", 0x23: "LEFT", 0x24: "RIGHT", 0x25: "SELECT", 0x26: "EXIT",
    0x27: "BACK", 0x28: "GUIDE", 0x29: "ACTIVE", 0x2A: "LIST", 0x2B: "LIST REPEAT", 0x2C: "INFO REPEAT",
    0x2D: "GUIDE REPEAT", 0x2E: "INFO",
    0x30: "VCR PLAY", 0x31: "VCR STOP", 0x32: "VCR PAUSE", 0x33: "VCR RWD", 0x34: "VCR FFD", 0x35: "VCR REC",
    0x36: "VCR BACK", 0x37: "VCR SKIP", 0x38: "VCR SKIP REPEAT", 0x3A: "VCR PLAY REPEAT",
    0x3B: "VCR PAUSE REPEAT", 0x3C: "VCR RWD REPEAT", 0x3D: "VCR FFD REPEAT", 0x3E: "VCR REC REPEAT",
    0x3F: "VCR BACK REPEAT",
    0x41: "RED", 0x42: "YELLOW", 0x43: "GREEN", 0x44: "BLUE", 0x45: "MENU REPEAT", 0x46: "ACTIVE REPEAT",
    0x4A: "RED REPEAT", 0x4B: "YELLOW REPEAT", 0x4C: "GREEN REPEAT", 0x4D: "BLUE REPEAT",
    0x51: "TV: VCR ALERT", 0x59: "VOLUME ALERT", 0x5A: "AV1/AV2/TV: IR ALERT 1", 0x5B: "DTV: IR ALERT",
    0x5C: "AV1/AV2/TV: IR ALERT 2", 0x5D: "TV: DTV ALERT", 0x5E: "AV1: DTV ALERT", 0x5F: "AV2: DTV ALERT",
    0x60: "0 REPEAT", 0x61: "1 REPEAT", 0x62: "2 REPEAT", 0x63: "3 REPEAT", 0x64: "4 REPEAT", 0x65: "5 REPEAT",
    0x66: "6 REPEAT", 0x67: "7 REPEAT", 0x68: "8 REPEAT", 0x69: "9 REPEAT",
    0x73: "FORMAT", 0x75: "FORMAT REPEAT", 0x80: "DTV: DTV&TV POWER ON", 0x81: "DTV: DTV&TV POWER OFF",
    0xD6: "SELECT RELEASE",
}


def get_dtv_button_label(button_id):
    return DTV_BUTTON_LABEL.get(button_id, "unknown")


def bitrow_set_bit(bitrow, bit_idx, bit_val):
    """Set a single bit in a bitrow at bit_idx position (no bounds checking in C)."""
    if bit_val == 0:
        bitrow[bit_idx >> 3] &= ~(1 << (7 - (bit_idx & 7))) & 0xFF
    else:
        bitrow[bit_idx >> 3] |= (1 << (7 - (bit_idx & 7)))


def bitrow_dpwm_decode(bitrow, bit_len, start, bitrow_buf):
    """Differential PWM decode (only symbol transitions count). Returns ``(decoded_len, sync_pos, sync_len)``;
    see the C source for the exact semantics."""
    bitrow_buf_pos = -1
    cur_symbol_len = 0xFFFFFFFF  # unsigned cur_symbol_len = -1
    sync_pos = start
    sync_len = 0
    sync_in_progress = 1
    prev_bit = 0xff  # So it's always different than the first bit

    for bitrow_pos in range(start, bit_len):
        this_bit = bitrow_get_bit(bitrow, bitrow_pos)
        if this_bit == prev_bit:
            cur_symbol_len = u32(cur_symbol_len + 1)
            if cur_symbol_len > 1:
                sync_in_progress = 1
        else:
            if sync_in_progress:
                sync_len = u32(cur_symbol_len + 1)
                sync_pos = u32(bitrow_pos - cur_symbol_len - 1)
                bitrow_buf_pos = -1
                sync_in_progress = 0
            else:
                if bitrow_buf_pos >= 0:
                    bitrow_set_bit(bitrow_buf, bitrow_buf_pos, cur_symbol_len)
                bitrow_buf_pos += 1
            cur_symbol_len = 0
        prev_bit = this_bit

    # If a sync was started at the end of the row, ignore it and the previous decoded bit
    if sync_in_progress:
        bitrow_buf_pos -= 1
    # If bad decode, just send back an empty result string.
    if bitrow_buf_pos < 0:
        bitrow_buf_pos = 0
    return bitrow_buf_pos, sync_pos, sync_len


@device(key="directv", name="DirecTV RC66RX Remote Control", modulation=FSK_PULSE_PCM, short_width=600,
        long_width=600, gap_limit=30000, reset_limit=50000,
        fields=["model", "id", "button_id", "button_name", "event", "mic"])
def directv_decode(decoder, bitbuffer):
    bitrow = bytearray(13)  # space for a possibly modified bitbuffer row, up to 99 bits
    dtv_buf = bytearray(13)  # decoded bitrow data, 40 bits (5 bytes)

    r = 0
    bit_len = u8(bitbuffer.bits_per_row[r])  # uint8_t bit_len
    if bit_len < ROW_BITLEN_MIN or bit_len > ROW_BITLEN_MAX:
        decoder.logf(2, "directv_decode", "incorrect number of bits in bitbuffer: %d (expected between %d and %d).",
                     bit_len, ROW_BITLEN_MIN, ROW_BITLEN_MAX)
        return DECODE_FAIL_SANITY

    bitbuffer.extract_bytes(r, 0, bitrow, bit_len)

    # Decode the message symbols
    dtv_bit_len, row_sync_pos, row_sync_len = bitrow_dpwm_decode(bitrow, bit_len, 0, dtv_buf)
    decoder.log_bitrow(2, "directv_decode", dtv_buf, dtv_bit_len,
                       "SYNC at pos:%u for %u symbols. DPWM Decoded Message" % (row_sync_pos, row_sync_len))

    # Make sure we have exactly 40 bits (DTV_BITLEN_MAX)
    if dtv_bit_len != DTV_BITLEN_MAX:
        decoder.logf(2, "directv_decode", "Incorrect number of decoded bits: %u (should be %d).", dtv_bit_len,
                     DTV_BITLEN_MAX)
        return DECODE_ABORT_LENGTH

    # First byte should be 0x10 (model number?)
    if dtv_buf[0] != 0x10:
        decoder.logf(2, "directv_decode", "Incorrect Model ID number: 0x%02X (should be 0x10).", dtv_buf[0])
        return DECODE_FAIL_SANITY

    # Validate Checksum
    checksum_1 = ((dtv_buf[0] >> 4) + (dtv_buf[0] & 0x0F) + (dtv_buf[1] >> 4) + (dtv_buf[1] & 0x0F) +
                  (dtv_buf[2] >> 4) + (dtv_buf[2] & 0x0F) + (dtv_buf[3] >> 4) + (dtv_buf[3] & 0x0F) +
                  (dtv_buf[4] >> 4)) & 0x0F
    checksum_2 = dtv_buf[4] & 0x0F
    if checksum_1 != checksum_2:
        decoder.logf(2, "directv_decode", "Checksum failed: 0x%01X should match 0x%01X", checksum_1, checksum_2)
        return DECODE_FAIL_MIC

    # Get Device ID
    dtv_device_id = dtv_buf[1] << 12 | dtv_buf[2] << 4 | dtv_buf[3] >> 4
    if dtv_device_id > 999999:
        decoder.logf(2, "directv_decode", "Bad Device ID: %u (should be between 000000 and 999999).", dtv_device_id)
        return DECODE_FAIL_SANITY

    # Get Button ID, assuming all byte values are valid.
    dtv_button_id = u8(dtv_buf[3] << 4 | dtv_buf[4] >> 4)

    data = data_make(
        "model", "", DATA_STRING, "DirecTV-RC66RX",
        "id", "", DATA_FORMAT, "%06d", DATA_INT, dtv_device_id,
        "button_id", "", DATA_FORMAT, "0x%02X", DATA_INT, dtv_button_id,
        "button_name", "", DATA_STRING, get_dtv_button_label(dtv_button_id),
        "event", "", DATA_STRING, "INITIAL" if row_sync_len > ROW_SYNC_SHORT_LEN else "REPEAT",
        "mic", "Integrity", DATA_STRING, "CHECKSUM",
        None)
    decoder.output_data(data)
    return 1
