"""Microchip HCS362 KeeLoq Code Hopping Encoder based remotes (PWM mode 0 and MC mode 1).

Ported from rtl_433 src/devices/hcs362.c (GPL-2.0-or-later), Copyright (C) 2024 Christian W. Zuckschwerdt
<zany@triq.net>.

69 bits, LSB first: 32 bit encrypted portion, 28 bit serial, 4 bit function code (S3, S0, S1, S2), battery low,
2 bit CRC (datasheet equation 3-1), 2 bit queue.
"""
from ..bit_util import reverse8
from ..bitbuffer import BitBuffer
from ..constants import (DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, DECODE_FAIL_MIC,
                         DECODE_FAIL_SANITY, OOK_PULSE_PCM, OOK_PULSE_PWM)
from ..output import data_make
from ..registry import device


def hcs362_crc(b):
    """Compute the 2-bit CRC per datasheet Equation 3-1 over the 65 bits preceding the CRC bits."""
    crc0 = 0
    crc1 = 0
    for n in range(65):
        d = (b[n // 8] >> (7 - (n % 8))) & 1
        next_crc1 = crc0 ^ d
        next_crc0 = crc0 ^ d ^ crc1
        crc0 = next_crc0
        crc1 = next_crc1
    return crc1 << 1 | crc0


def hcs362_decode(decoder, bitbuffer):
    if decoder.modulation == OOK_PULSE_PCM:
        # Check preamble
        if bitbuffer.bits_per_row[0] < 12 * 2 - 8 or bitbuffer.bits_per_row[0] > 12 * 2 + 8:
            decoder.log(2, "hcs362_decode", "Preamble not found")
            return DECODE_ABORT_LENGTH
        # Reject codes with an incorrect preamble (expected 0xaaaaaa)
        b = bitbuffer.bb[0]
        if b[0] != 0xaa or b[1] != 0xaa or b[2] != 0xaa:
            decoder.log(2, "hcs362_decode", "Preamble invalid")
            return DECODE_ABORT_EARLY
        # Reject codes of wrong length (71 data+start/stop bits, MC coded)
        if bitbuffer.bits_per_row[1] < 71 * 2 or bitbuffer.bits_per_row[1] > 72 * 2 + 4:
            decoder.log(2, "hcs362_decode", "Data length invalid")
            return DECODE_ABORT_LENGTH

        # Second row is data
        b = bitbuffer.bb[1]
        # Check for the start bit
        if (b[0] & 0xc0) != 0x80:
            decoder.log(2, "hcs362_decode", "Startbit not found")
            return DECODE_ABORT_EARLY
        # MC decode, excluding the start bit
        msg = BitBuffer()
        len_ = bitbuffer.manchester_decode(1, 2, msg, 72)
        decoder.log_bitbuffer(1, "hcs362_decode", msg, "Decoded")

        # Reject codes of wrong length
        if len_ < 69 + 1:
            return DECODE_ABORT_LENGTH

        msg.invert()  # want G.E.Thomas, not IEEE 802.3
        b = msg.bb[0]
    else:
        # Reject codes of wrong length
        if bitbuffer.bits_per_row[0] != 12 or bitbuffer.bits_per_row[1] != 69:
            return DECODE_ABORT_LENGTH

        # Reject codes with an incorrect preamble (expected 0xfff)
        b = bitbuffer.bb[0]
        if b[0] != 0xff or (b[1] & 0xf0) != 0xf0:
            decoder.log(2, "hcs362_decode", "Preamble not found")
            return DECODE_ABORT_EARLY

        # Second row is data
        b = bitbuffer.bb[1]

    # No need to decode/extract values for simple test
    if (b[1] == 0xff and b[2] == 0xff and b[3] == 0xff and b[4] == 0xff
            and b[5] == 0xff and b[6] == 0xff and b[7] == 0xff):
        decoder.log(2, "hcs362_decode", "DECODE_FAIL_SANITY data all 0xff")
        return DECODE_FAIL_SANITY

    # Status byte: bit64 VLOW, bit65 CRC0, bit66 CRC1, bit67 QUEUE0, bit68 QUEUE1
    actual_crc = ((b[8] >> 6) & 1) | (((b[8] >> 5) & 1) << 1)
    if actual_crc != hcs362_crc(b):
        decoder.log(2, "hcs362_decode", "CRC invalid")
        return DECODE_FAIL_MIC

    # The transmission is LSB first, big endian.
    encrypted = (reverse8(b[3]) << 24) | (reverse8(b[2]) << 16) | (reverse8(b[1]) << 8) | reverse8(b[0])
    serial = (reverse8(b[7] & 0xf0) << 24) | (reverse8(b[6]) << 16) | (reverse8(b[5]) << 8) | reverse8(b[4])
    btn = b[7] & 0x0f
    btn_num = (btn & 0x08) | ((btn & 0x01) << 2) | (btn & 0x02) | ((btn & 0x04) >> 2)  # S3, S0, S1, S2
    battery_low = int((b[8] & 0x80) == 0x80)
    queue = ((b[8] >> 4) & 1) | (((b[8] >> 3) & 1) << 1)

    encrypted_str = "%08X" % encrypted
    serial_str = "%07X" % serial

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Microchip-HCS362",
        "id", "", DATA_STRING, serial_str,
        "battery_ok", "Battery", DATA_INT, int(not battery_low),
        "button", "Button", DATA_INT, btn_num,
        "repeat", "Repeat", DATA_INT, queue,
        "encrypted", "", DATA_STRING, encrypted_str,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1


_FIELDS = ["model", "id", "battery_ok", "button", "repeat", "encrypted", "mic"]

device(key="hcs362_pwm", name="Microchip HCS362 KeeLoq PWM", modulation=OOK_PULSE_PWM, short_width=200,
       long_width=400, gap_limit=550, reset_limit=900, tolerance=50, fields=_FIELDS)(hcs362_decode)
device(key="hcs362_mc", name="Microchip HCS362 KeeLoq MC", modulation=OOK_PULSE_PCM, short_width=214,
       long_width=214, gap_limit=600, reset_limit=900, tolerance=50, fields=_FIELDS)(hcs362_decode)
