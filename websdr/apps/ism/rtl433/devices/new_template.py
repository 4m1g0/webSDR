"""Template decoder for DEVICE, tested with BRAND, BRAND.

Ported from rtl_433 src/devices/new_template.c (GPL-2.0-or-later), Copyright (C) 2016 Benjamin Larsson.

This is the starting-point template of rtl_433: disabled and hidden (``disabled=3``), kept for completeness so that every
C ``r_device`` has a Python counterpart. It can not be enabled by default.
"""
from ..bit_util import crc8
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_OTHER, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="new_template", name="Template decoder", modulation=OOK_PULSE_PPM, short_width=132,  # short gap is 132 us
        long_width=224,  # long gap is 224 us
        gap_limit=300,  # some distance above long
        reset_limit=1000,  # a bit longer than packet gap
        disabled=3,  # disabled and hidden, use 0 if there is a MIC, 1 otherwise
        fields=["model", "id", "data", "mic"])
def new_template_decode(decoder, bitbuffer):
    # If you expect the bits flipped with respect to the demod invert the whole bit buffer.
    bitbuffer.invert()

    # Either, if you expect just a single packet loop over all rows and collect or output data:
    for r in range(bitbuffer.num_rows):
        b = bitbuffer.bb[r]

        # Message is expected to be 68 bits long
        if bitbuffer.bits_per_row[r] < 68:
            continue  # not enough bits

        if b[0] != 0x42:
            continue  # magic header not found

    # Or, if you expect repeated packets find a suitable row:
    # The message is repeated as 5 packets, require at least 3 repeated packets of 68 bits.
    r = bitbuffer.find_repeated_row(3, 68)
    if r < 0 or bitbuffer.bits_per_row[r] > 68 + 16:
        return DECODE_ABORT_LENGTH

    b = bitbuffer.bb[r]

    # Example message should start with 0xAA
    if b[0] != 0xaa:
        return DECODE_ABORT_EARLY  # Messages start of 0xAA not found

    # parity check: odd parity on bits [0 .. 67], i.e. 8 bytes and a nibble.
    parity = b[0] ^ b[1] ^ b[2] ^ b[3] ^ b[4] ^ b[5] ^ b[6] ^ b[7]  # parity as byte
    parity = (parity >> 4) ^ (parity & 0xF)  # fold to nibble
    parity ^= b[8] >> 4  # add remaining nibble
    parity = (parity >> 2) ^ (parity & 0x3)  # fold to 2 bits
    parity = (parity >> 1) ^ (parity & 0x1)  # fold to 1 bit

    if not parity:
        decoder.log(1, "new_template_decode", "parity check failed")
        return DECODE_FAIL_MIC

    # Check message integrity (Checksum example)
    if ((b[0] + b[1] + b[2] + b[3] - b[4]) & 0xFF) != 0:
        decoder.log(1, "new_template_decode", "checksum error")
        return DECODE_FAIL_MIC

    # Check message integrity (CRC example): 6 data bytes and then a CRC8 byte
    chk = crc8(b, 7, 0x07, 0x00)
    if chk != 0:
        decoder.log(1, "new_template_decode", "bad CRC")
        return DECODE_FAIL_MIC

    # Now that message "envelope" has been validated, start parsing data.
    msg_type = b[1]
    sensor_id = (b[2] << 8) | b[3]
    value = (b[4] << 8) | b[5]

    # A message type byte of 0x10 is expected
    if msg_type != 0x10:
        return DECODE_FAIL_OTHER

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "New-Template",
        "id", "", DATA_INT, sensor_id,
        "data", "", DATA_INT, value,
        "mic", "", DATA_STRING, "CHECKSUM"))  # CRC, CHECKSUM, or PARITY

    # Return 1 if message successfully decoded
    return 1
