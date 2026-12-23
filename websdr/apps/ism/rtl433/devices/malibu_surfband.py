"""Malibu Boats Surf Band remote.

Ported from rtl_433 src/devices/malibu_surfband.c (GPL-2.0-or-later), Copyright (C) 2026 Luke Young.

Malibu Boats Surf Band remote, 8 buttons, model 26DRF8/LR2000. FSK_PCM, 1200 baud, 433.00 MHz.
Frame: PREAMBLE:40b SYNC:16h LEN:8h 'B' 'U' BTN:8h BTN:8h 'O' 'N' BTN:8h '\\r' CRC:16h (CRC-16 poly 0x8005 init 0).
"""
from ..bit_util import crc16
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device

_BUTTON_NAMES = {
    0x00: "Release", 0x01: "Surf Left", 0x02: "Wedge Up", 0x03: "Volume Down", 0x05: "Wedge Down",
    0x07: "Surf Right", 0x08: "Speed Up", 0x0a: "Volume Up", 0x0b: "Speed Down", 0xaa: "Hold",
}


def malibu_surfband_button_name(button):
    return _BUTTON_NAMES.get(button, "Unknown")


@device(key="malibu_surfband", name="Malibu Boats Surf Band remote", modulation=FSK_PULSE_PCM, short_width=833,
        long_width=833, gap_limit=15000, reset_limit=17000, fields=["model", "button", "button_name", "mic"])
def malibu_surfband_decode(decoder, bitbuffer):
    # Si443x default sync word, the preamble ends in either polarity
    sync = bytes([0x2d, 0xd4])

    # Each frame is a single row
    pos = bitbuffer.search(0, 0, sync, 16)
    if pos >= bitbuffer.bits_per_row[0]:
        return DECODE_ABORT_EARLY
    pos += 16

    if bitbuffer.bits_per_row[0] - pos < 88:
        return DECODE_ABORT_LENGTH

    b = bytearray(11)
    bitbuffer.extract_bytes(0, pos, b, 88)

    if b[0] != 0x08:
        return DECODE_ABORT_LENGTH

    if crc16(b, 11, 0x8005, 0x0000) != 0:
        decoder.log_bitrow(1, "malibu_surfband_decode", b, 88, "CRC invalid")
        return DECODE_FAIL_MIC

    if (b[1] != ord('B') or b[2] != ord('U') or b[5] != ord('O') or b[6] != ord('N') or b[8] != ord('\r')
            or b[3] != b[4] or b[3] != b[7]):
        decoder.log_bitrow(1, "malibu_surfband_decode", b, 88, "Unexpected payload")
        return DECODE_FAIL_SANITY

    button = b[3]

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Malibu-SurfBand",
        "button", "Button", DATA_FORMAT, "%02x", DATA_INT, button,
        "button_name", "Button name", DATA_STRING, malibu_surfband_button_name(button),
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
