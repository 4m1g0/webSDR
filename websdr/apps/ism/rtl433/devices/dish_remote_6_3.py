"""Decoder for UHF Dish Remote Control 6.3.

Ported from rtl_433 src/devices/dish_remote_6_3.c (GPL-2.0-or-later), Copyright (C) 2018 David E. Tiller.

PPM: 0 = 400 us pulse + 1692 us gap, 1 = 400 us pulse + 2812 us gap, 16 bit packets "BBBBBB10 101X1XXX"
(B = button pressed, big-endian), sent 7 times per button press.
"""
from ..constants import (DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device

MYDEVICE_BITLEN = 16
MYDEVICE_MINREPEATS = 3

BUTTON_MAP = [
    "Undefined",  # 0
    "Undefined",  # 1
    "Swap",  # 2
    "Undefined",  # 3
    "Position",  # 4
    "PIP",  # 5
    "DVR",  # 6
    "Undefined",  # 7
    "Skip Forward",  # 8
    "Skip Backward",  # 9
    "Undefined",  # 10
    "Dish Button",  # 11
    "Undefined",  # 12
    "Forward",  # 13
    "Backward",  # 14
    "TV Power",  # 15
    "Reset",  # 16
    "Undefined",  # 17
    "Undefined",  # 18
    "Undefined",  # 19
    "Undefined",  # 20
    "Undefined",  # 21
    "SAT",  # 22
    "Mute/Volume Up/Volume Down",  # 23
    "Undefined",  # 24
    "#/Search",  # 25
    "*/Format",  # 26
    "Undefined",  # 27
    "Undefined",  # 28
    "Undefined",  # 29
    "Stop",  # 30
    "Pause",  # 31
    "Record",  # 32
    "Channel Down",  # 33
    "Undefined",  # 34
    "Left",  # 35
    "Recall",  # 36
    "Channel Up",  # 37
    "Undefined",  # 38
    "Right",  # 39
    "TV/Video",  # 40
    "View/Live TV",  # 41
    "Undefined",  # 42
    "Guide",  # 43
    "Undefined",  # 44
    "Cancel",  # 45
    "Digit 0",  # 46
    "Select",  # 47
    "Page Up",  # 48
    "Digit 9",  # 49
    "Digit 8",  # 50
    "Digit 7",  # 51
    "Menu",  # 52
    "Digit 6",  # 53
    "Digit 5",  # 54
    "Digit 4",  # 55
    "Page Down",  # 56
    "Digit 3",  # 57
    "Digit 2",  # 58
    "Digit 1",  # 59
    "Play",  # 60
    "Dish Power",  # 61
    "Undefined",  # 62
    "Info",  # 63
]


@device(key="dish_remote_6_3", name="Dish remote 6.3", modulation=OOK_PULSE_PPM, short_width=1692,
        long_width=2812, gap_limit=4500, reset_limit=9000, disabled=1, fields=["model", "button"])
def dish_remote_6_3_callback(decoder, bitbuffer):
    decoder.log_bitbuffer(2, "dish_remote_6_3_callback", bitbuffer, "")

    r = bitbuffer.find_repeated_row(MYDEVICE_MINREPEATS, MYDEVICE_BITLEN)
    if r < 0 or bitbuffer.bits_per_row[r] > MYDEVICE_BITLEN:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[r]

    # Check fixed bits to prevent misreads
    if (b[0] & 0x03) != 0x02 or (b[1] & 0xe8) != 0xa8:
        return DECODE_FAIL_SANITY

    button = b[0] >> 2
    button_string = BUTTON_MAP[button]

    data = data_make(
        "model", "", DATA_STRING, "Dish-RC63",
        "button", "", DATA_STRING, button_string,
        None)
    decoder.output_data(data)
    return 1
