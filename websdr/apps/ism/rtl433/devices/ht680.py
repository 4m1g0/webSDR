"""HT680 based Remote control (broadly similar to x1527 protocol).

Ported from rtl_433 src/devices/ht680.c (GPL-2.0-or-later), Copyright (C) 2016 Igor Polovnikov.

- short is 850 us gap 260 us pulse
- long is 434 us gap 663 us pulse
"""
from ..constants import DATA_FORMAT, DATA_INT, DATA_STRING, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device


@device(key="ht680", name="HT680 Remote control", modulation=OOK_PULSE_PWM, short_width=200, long_width=600,
        gap_limit=1200, reset_limit=14000,
        fields=["model", "id", "button1", "button2", "button3", "button4", "tristate"])
def ht680_callback(decoder, bitbuffer):
    b = bytearray(6)  # 36 bits
    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] != 41 or (bitbuffer.bb[row][0] & 0xf8) != 0xa8:
            continue  # DECODE_ABORT_LENGTH
        # remove the 5 sync bits
        bitbuffer.extract_bytes(row, 5, b, 36)
        if ((b[1] & 0xf0) != 0xa0 or (b[2] & 0x0c) != 0x08 or (b[3] & 0x30) != 0x20 or (b[4] & 0xf0) != 0xa0):
            continue  # DECODE_ABORT_EARLY
        # Tristate coding
        tristate = []
        for byte in range(5):
            for bit in range(7, 0, -2):
                v = (b[byte] >> (bit - 1)) & 0x03
                tristate.append({0: '0', 1: 'X', 2: 'Z', 3: '1'}[v])
        tristate = "".join(tristate[:-2])  # remove last two unused bits
        address = (b[0] << 12) | (b[1] << 4) | (b[2] >> 4)
        button1 = (b[3] >> 0) & 0x03
        button2 = (b[3] >> 2) & 0x03
        button3 = (b[3] >> 6) & 0x03
        button4 = (b[2] >> 0) & 0x03
        data = data_make(
            "model", "", DATA_STRING, "HT680-Remote",
            "id", "Address", DATA_FORMAT, "0x%06X", DATA_INT, address,
            "button1", "Button 1", DATA_STRING, "PRESSED" if button1 == 3 else "",
            "button2", "Button 2", DATA_STRING, "PRESSED" if button2 == 3 else "",
            "button3", "Button 3", DATA_STRING, "PRESSED" if button3 == 3 else "",
            "button4", "Button 4", DATA_STRING, "PRESSED" if button4 == 3 else "",
            "tristate", "Tristate code", DATA_STRING, tristate)
        decoder.output_data(data)
        return 1
    return 0
