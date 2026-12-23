"""Nice Flor-s remote for gates.

Ported from rtl_433 src/devices/nice_flor_s.c (GPL-2.0-or-later), Copyright (C) 2020 Samuel Tardieu <sam@rfc1149.net>.

A packet is made of 52 bits (13 nibbles S0 to S12): button ID, retransmission count, 28 bit encrypted serial number,
16 bit encrypted rolling code. Nice One remotes repeat the protocol with 20 additional bits (72 bits).
Protocol analysis: http://phreakerclub.com/1615
"""
from ..bit_util import u32
from ..constants import DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, OOK_PULSE_PWM
from ..output import data_make
from ..registry import device

LEAF_NODE = [
    25, 5, 63, 97, 203, 109, 69, 10, 3, 7, 64, 5, 71, 134, 180, 74,
    41, 158, 102, 199, 93, 118, 175, 101, 60, 77, 143, 174, 103, 148, 29, 85,
]


def xor_array(p, k):
    for i in range(1, 6):
        p[i] ^= k


def pl_reverse(p):
    k = ~p[4] & 0xFF
    p[5] = ~p[5] & 0xFF
    p[4] = ~p[2] & 0xFF
    p[2] = ~p[0] & 0xFF
    p[0] = k
    k = ~p[3] & 0xFF
    p[3] = ~p[1] & 0xFF
    p[1] = k

    for y in range(2):
        k = (LEAF_NODE[p[0] >> 3] + 0x25) & 0xFF
        xor_array(p, k)
        p[5] &= 0x0f
        p[0] ^= k & 0x7
        k = LEAF_NODE[p[0] & 0x1f]
        xor_array(p, k)
        p[5] &= 0x0f
        p[0] ^= k & 0xe0
        if y == 0:
            k = p[0]
            p[0] = p[1]
            p[1] = k
    return (p[1] << 8) | p[0]


@device(key="nice_flor_s", name="Nice Flor-s remote control for gates", modulation=OOK_PULSE_PWM, short_width=500,
        long_width=1000, sync_width=1500, gap_limit=2000, reset_limit=5000, tolerance=100, disabled=1,
        fields=["model", "button", "serial", "code", "count"])
def nice_flor_s_decode(decoder, bitbuffer):
    b = bitbuffer.bb[0]
    t_buf = [0] * 7
    p = [0] * 7

    if bitbuffer.num_rows != 2 or bitbuffer.bits_per_row[1] != 0:
        return DECODE_ABORT_EARLY

    if bitbuffer.bits_per_row[0] != 52 and bitbuffer.bits_per_row[0] != 72:
        return DECODE_ABORT_LENGTH

    bitbuffer.invert()

    decoder.log_bitbuffer(1, "nice_flor_s_decode", bitbuffer, "nice_flor_s:")

    t_buf[0] = (b[0] >> 4) & 0x0f
    for i in range(6):
        t_buf[i + 1] = ((b[i] << 4) & 0xf0) | ((b[i + 1] >> 4) & 0x0f)

    p[5] = t_buf[1] & 0x0f
    p[4] = t_buf[2]
    p[3] = t_buf[3]
    p[2] = t_buf[4]
    p[1] = t_buf[5]
    p[0] = t_buf[6]

    code = pl_reverse(p)

    serial = u32((p[5] << 24) | (p[4] << 16) | (p[3] << 8) | p[2])
    button_id = t_buf[0] & 0x0f
    count = ((t_buf[1] >> 4) & 0x0f) ^ (t_buf[0] & 0x0f) ^ 0x0f

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Nice-FlorS",
        "button", "Button ID", DATA_INT, button_id,
        "serial", "Serial", DATA_FORMAT, "%07x", DATA_INT, serial,
        "code", "Code", DATA_FORMAT, "%04x", DATA_INT, code,
        "count", "", DATA_INT, count))
    return 1
