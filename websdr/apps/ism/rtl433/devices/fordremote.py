"""Ford Car Key.

Ported from rtl_433 src/devices/fordremote.c (GPL-2.0-or-later), Copyright (C) the rtl_433 contributors.

Identifies the event but does not attempt to decrypt the rolling code. Example rows (DMC):

    [00] {1} 80 : 1
    [01] {9} 00 80 : 00000000 1
    [02] {1} 80 : 1
    [03] {78} 03 e0 01 e4 e0 90 52 97 39 60
"""
from ..constants import DATA_INT, DATA_STRING, OOK_PULSE_DMC
from ..output import data_make
from ..registry import device


@device(key="fordremote", name="Ford Car Key", modulation=OOK_PULSE_DMC, short_width=250, long_width=500,
        reset_limit=4000, tolerance=50, disabled=1,  # does not attempt to decrypt the rolling code
        fields=["model", "id", "code"])
def fordremote_callback(decoder, bitbuffer):
    found = 0

    # expect {1} {9} {1} preamble
    for i in range(3, bitbuffer.num_rows):
        if bitbuffer.bits_per_row[i] < 78:
            continue  # DECODE_ABORT_LENGTH

        # Validate preamble
        if (bitbuffer.bits_per_row[i - 3] != 1 or bitbuffer.bits_per_row[i - 1] != 1
                or bitbuffer.bits_per_row[i - 2] != 9 or bitbuffer.bb[i - 2][0] != 0):
            continue  # DECODE_ABORT_EARLY

        decoder.log_bitbuffer(1, "fordremote_callback", bitbuffer, "")

        bytes_ = bitbuffer.bb[i]
        device_id = (bytes_[0] << 16) | (bytes_[1] << 8) | bytes_[2]
        code = bytes_[7]

        decoder.output_data(data_make(
            "model", "model", DATA_STRING, "Ford-CarRemote",
            "id", "device-id", DATA_INT, device_id,
            "code", "data", DATA_INT, code))

        found += 1
    return found
