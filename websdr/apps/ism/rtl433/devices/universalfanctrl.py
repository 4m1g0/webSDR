"""Universal (Reverseable) 24V Fan Controller.

Ported from rtl_433 src/devices/universalfanctrl.c (GPL-2.0-or-later), Copyright (C) 2025 Marcel Verpaalen <marcel@verpaalen.com>.

PWM encoding, 0 is a 756 us pulse and 252 us gap, 1 is a 256 us pulse and 756 us gap. A transmission starts with a pulse of
3616 us, followed by 7 repeated packets, each with an 8200 us gap. Data layout:

    AAAAAAAAAAAAAAAAAAAABBBBBRRRRCCCC1

- A: 20 bit Address / id; B: 5-bit buttoncode; R: 3 bit rolling counter; C: 4 bit Checksum, init 0x0A; 1: Always 1
"""
from ..bit_util import xor_bytes
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC, DECODE_FAIL_SANITY,
                         OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device

_BUTTONS = {
    0x19: "All Off", 0x17: "Light On/Off", 0x1b: "Forward", 0x0a: "Fan", 0x0e: "Reverse", 0x09: "Fan Off",
    0x0f: "Speed 1", 0x0d: "Speed 2", 0x03: "Speed 3", 0x15: "Speed 4", 0x10: "Speed 5", 0x13: "speed 6",
    0x1d: "1H", 0x16: "2H", 0x06: "3H",
}


@device(key="universalfanctrl", name="Universal (Reverseable) 24V Fan Controller", modulation=OOK_PULSE_PWM,
        short_width=256, long_width=756, gap_limit=8000, sync_width=3616, reset_limit=8800,
        fields=["model", "id", "button", "button_code", "counter", "mic"])
def universalfan_decode(decoder, bitbuffer):
    row = bitbuffer.find_repeated_row(3, 33)
    if row < 0:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[row]

    if not (b[4] & 0x80):
        decoder.log(1, "universalfan_decode", "Fixed trailing bit not set.")
        return DECODE_FAIL_SANITY

    sum_ = xor_bytes(b, 4)  # xor message bytes, last byte also has the checksum
    sum_ = (sum_ >> 4) ^ (sum_ & 0xf)  # fold nibbles
    if sum_ != 0xa:
        decoder.log(1, "universalfan_decode", "Checksum error.")
        return DECODE_FAIL_MIC

    address = (b[0] << 12) + (b[1] << 4) + (b[2] >> 4)  # @0 {20};
    button = ((b[2] & 0x0F) << 1) + ((b[3] & 0x80) >> 7)  # @20 {5}
    counter = (b[3] & 0x7F) >> 4  # @25 {3}

    button_str = _BUTTONS.get(button, "Unknown")

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "UniFan-24V",
        "id", "Transmitter ID", DATA_INT, address,
        "button", "Button", DATA_STRING, button_str,
        "button_code", "Button Code", DATA_INT, button,
        "counter", "Rolling Counter", DATA_INT, counter,
        "mic", "", DATA_STRING, "CHECKSUM"))
    return 1
