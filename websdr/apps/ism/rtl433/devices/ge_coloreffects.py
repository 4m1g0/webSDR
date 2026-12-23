"""GE Color Effects Remote.

Ported from rtl_433 src/devices/ge_coloreffects.c (GPL-2.0-or-later), Copyright (C) 2017 Luke Cyca <me@lukecyca.com>,
Christian W. Zuckschwerdt <zany@triq.net>.

Previous work decoding this device: https://lukecyca.com/2013/g35-rf-remote.html and
http://www.deepdarc.com/2010/11/27/hacking-christmas-lights/
"""
from ..bitbuffer import BitBuffer
from ..constants import (DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, FSK_PULSE_PCM)
from ..output import data_make
from ..registry import device


def bit(bytes_, b):
    """Helper to access a single bit (copied from bitbuffer.c)."""
    return bytes_[b >> 3] >> (7 - (b & 7)) & 1


def ge_decode(inbuf, row, start, outbuf):
    """Decodes the following encoding scheme: 10 = 0, 1100 = 1."""
    bits = inbuf.bb[row]
    length = inbuf.bits_per_row[row]
    ipos = start

    while ipos < length:
        bit1 = bit(bits, ipos)
        ipos += 1
        bit2 = bit(bits, ipos)
        ipos += 1

        if bit1 == 1 and bit2 == 0:
            outbuf.add_bit(0)
        elif bit1 == 1 and bit2 == 1:
            # Get two more bits
            bit1 = bit(bits, ipos)
            ipos += 1
            bit2 = bit(bits, ipos)
            ipos += 1
            if bit1 == 0 and bit2 == 0:
                outbuf.add_bit(1)
            else:
                break
        else:
            break

    return ipos


def ge_coloreffects_decode(decoder, bitbuffer, row, start_pos):
    packet_bits = BitBuffer()

    ge_decode(bitbuffer, row, start_pos, packet_bits)

    # Decoded frame format is: Preamble, two zero bits, 6-bit Device ID, 8-bit Command, one zero bit

    # Frame should be 17 decoded bits (not including preamble)
    if packet_bits.bits_per_row[0] != 17:
        return DECODE_ABORT_LENGTH

    b = packet_bits.bb[0]

    # First two bits must be 0
    if b[0] & 0xc0:
        return DECODE_FAIL_SANITY

    # Last bit must be 0
    if b[2] & 0x80:
        return DECODE_FAIL_SANITY

    # Extract device ID: since the first two bits are zero, we'll just take the entire first byte
    device_id = b[0]

    # Extract command from the second byte
    command = b[1]

    if command == 0x5a:
        cmd = "change"
    elif command == 0xaa:
        cmd = "on"
    elif command == 0x55:
        cmd = "off"
    else:
        cmd = "0x%x" % command

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "GE-ColorEffects",
        "id", "", DATA_FORMAT, "0x%x", DATA_INT, device_id,
        "command", "", DATA_STRING, cmd))
    return 1


@device(key="ge_coloreffects", name="GE Color Effects", modulation=FSK_PULSE_PCM, short_width=52, long_width=52,
        reset_limit=450,  # Maximum gap size before End Of Message [us].
        fields=["model", "id", "command"])
def ge_coloreffects_callback(decoder, bitbuffer):
    # Frame preamble:
    # 11001100 11001100 11001100 11001100 11001100 11111111 00000000
    # c   c    c   c    c   c    c   c    c   c    f   f    0   0
    preamble_pattern = bytes([0xcc, 0xff, 0x00])
    # Sync pulse/gap might be sliced short
    preamble_pattern2 = bytes([0xcc, 0xfe, 0x00])

    bitpos = 0
    ret = 0
    events = 0
    n = bitbuffer.bits_per_row[0]

    # Find a preamble with enough bits after it that it could be a complete packet
    # (if the device id and command were all zeros)
    def find():
        for pattern, nbits in ((preamble_pattern, 24), (preamble_pattern, 23), (preamble_pattern2, 23),
                               (preamble_pattern2, 22)):
            found = bitbuffer.search(0, bitpos, pattern, nbits) + nbits
            if found + 33 <= n:
                return found
        return None

    while True:
        found = find()
        if found is None:
            break
        bitpos = found
        ret = ge_coloreffects_decode(decoder, bitbuffer, 0, bitpos)
        if ret > 0:
            events += ret
        bitpos += 1

    return events if events > 0 else ret
