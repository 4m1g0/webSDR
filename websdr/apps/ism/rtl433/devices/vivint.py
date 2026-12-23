"""Vivint Door/Window Sensors (345.0 MHz), V-DW21R-345 / V-DW11-345.

Ported from rtl_433 src/devices/vivint.c (GPL-2.0-or-later), Copyright (C) 2026 Benjamin Larsson <banan@ludd.ltu.se>.

OOK Manchester (zerobit), 0xFFFE preamble, 96 bit (12 byte) packet. Decoded payload (80 data bits, 10 bytes) after the
preamble:

    TT CC CC FF II II II II RR RR

- T: 8 bit frame subtype (0x7a = DW11 door/window, 0x79 = GB2 glass-break, 0x74 = PIR2 motion, 0xd0 = startup beacon)
- C: 16 bit counter; F: 8 bit status byte, XORed with a per-device keystream; I: 32 bit device identifier; R: CRC

The status byte of 0x7a frames is XORed with a keystream of a Rabbit stream cipher core (RFC 4503, adapted by this protocol)
keyed with a 16 bit per-device seed which is not transmitted over the air. Supply the seeds at registration time
(``-R 342:0019-0507610=05c9,0019-0507743=dda9`` in rtl_433; here ``vivint_create("0019-0507610=05c9,...")``), otherwise
``state``/``contact_open`` are omitted and the raw payload is reported in ``data``.
"""
import re

from ..bit_util import crc16
from ..constants import (DATA_COND, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH,
                         DECODE_FAIL_MIC, DECODE_FAIL_SANITY, OOK_PULSE_MANCHESTER_ZEROBIT)
from ..output import data_make
from ..registry import decoder_create, device, get_devices

VIVINT_MSG_BIT_LEN = 80
VIVINT_MAX_SEEDS = 8
VIVINT_ENTRY_COUNTER = 0x17

_M32 = 0xFFFFFFFF
_M16 = 0xFFFF

# RFC 4503 SS2.5 counter-update constants A0..A7.
VIVINT_RABBIT_A = (0x4D34D34D, 0xD34D34D3, 0x34D34D34, 0x4D34D34D, 0xD34D34D3, 0x34D34D34, 0x4D34D34D, 0xD34D34D3)

_FIELDS = ["model", "id", "counter", "flags", "event_type", "state", "contact_open", "tamper", "reed", "alarm",
           "battery_low", "heartbeat", "data", "mic"]


class VivintRabbit:
    """``vivint_rabbit_t``: the Rabbit core state modelled as a flat 0x300 byte window."""

    __slots__ = ("m",)

    def __init__(self):
        self.m = bytearray(0x300)

    def r16(self, a):
        return self.m[a] | (self.m[a + 1] << 8)

    def w16(self, a, v):
        self.m[a] = v & 0xFF
        self.m[a + 1] = (v >> 8) & 0xFF

    def r32(self, a):
        return self.r16(a) | (self.r16(a + 2) << 16)

    def w32(self, a, v):
        v &= _M32
        self.w16(a, v & 0xffff)
        self.w16(a + 2, v >> 16)


def vivint_rotl32(x, n):
    return ((x << n) | (x >> (32 - n))) & _M32


def vivint_expand(seed):
    """Expands the 16-bit seed into the 8 words vivint_rabbit_key_setup() interleaves into X and C."""
    base = (seed ^ 0x0008) & _M16
    return [
        base,
        (base + 0x25) & _M16,
        (base - 0x04) & _M16,
        (base + 0x2c) & _M16,
        (base - 0x09) & _M16,
        (base - 0x1d) & _M16,
        base ^ 0x00f9,
        base ^ 0x0022,
    ]


def vivint_rabbit_key_setup(g):
    counter = g.r16(0x206)
    m = counter % 7
    g.w16(0x27a + m * 2, g.r16(0x27a + m * 2) + counter + m)
    g.w16(0x288, g.r16(0x288) ^ m)

    e = [g.r16(0x27a + 2 * i) for i in range(8)]
    x_words = [0] * 16
    c_words = [0] * 16
    for r in range(8):
        if r % 2 == 0:
            x_words[2 * r] = e[r]
            x_words[2 * r + 1] = e[(r + 1) % 8]
            c_words[2 * r] = e[(r + 5) % 8]
            c_words[2 * r + 1] = e[(r + 4) % 8]
        else:
            x_words[2 * r] = e[(r + 4) % 8]
            x_words[2 * r + 1] = e[(r + 5) % 8]
            c_words[2 * r] = e[(r + 1) % 8]
            c_words[2 * r + 1] = e[r]
    for i in range(16):
        g.w16(0x232 + 2 * i, x_words[i])
        g.w16(0x252 + 2 * i, c_words[i])


def vivint_rabbit_next_state(g):
    scratch = 0x294
    for r8 in range(8):
        lo = g.r16(0x252 + r8 * 4)
        hi = g.r16(0x254 + r8 * 4)
        g.w16(scratch + r8 * 4, lo)
        g.w16(scratch + 2 + r8 * 4, hi)

    lcg = (g.r32(0x272) + VIVINT_RABBIT_A[0]) & _M32
    g.w32(0x252, g.r32(0x252) + lcg)
    for r8 in range(1, 8):
        a = g.r32(0x252 + r8 * 4)
        b = g.r32(0x24e + r8 * 4)
        sub = g.r32(scratch - 4 + r8 * 4)
        borrow = 1 if b < sub else 0
        g.w32(0x252 + r8 * 4, a + VIVINT_RABBIT_A[r8] + borrow)
    borrow = 1 if g.r32(0x26e) < g.r32(0x2b0) else 0
    g.w16(0x272, borrow)
    g.w16(0x274, 0)

    for r8 in range(8):
        x = (g.r32(0x232 + r8 * 4) + g.r32(0x252 + r8 * 4)) & _M32
        lo = x & 0xffff
        hi = x >> 16
        xsq = (x * x) & _M32
        acc = ((lo * lo) >> 16) >> 1
        acc = (acc + lo * hi) & _M32
        acc >>= 15
        acc = (acc + hi * hi) & _M32
        acc ^= xsq
        g.w32(scratch + r8 * 4, acc)

    r11 = 7
    r10 = 6
    for r8 in (0, 2, 4, 6):
        t1 = vivint_rotl32(g.r32(scratch + r11 * 4), 16)
        t2 = vivint_rotl32(g.r32(scratch + r10 * 4), 16)
        g.w32(0x232 + r8 * 4, t1 + g.r32(scratch + r8 * 4) + t2)
        r11 = (r11 + 1) % 8
        r10 = (r10 + 1) % 8
        t3 = vivint_rotl32(g.r32(scratch + r11 * 4), 8)
        g.w32(0x236 + r8 * 4, t3 + g.r32(scratch + 4 + r8 * 4) + g.r32(scratch + r10 * 4))
        r11 = (r11 + 1) % 8
        r10 = (r10 + 1) % 8


def vivint_rabbit_counter_remix(g):
    """RFC 4503 SS2.3 post-key-setup counter reinitialization: Cj ^= X(j+4 mod 8)."""
    for r10 in range(8):
        r11 = r10 * 4
        r14 = ((r10 + 4) % 8) * 4
        g.w16(0x252 + r11, g.r16(0x252 + r11) ^ g.r16(0x232 + r14))
        g.w16(0x254 + r11, g.r16(0x254 + r11) ^ g.r16(0x234 + r14))


def vivint_rabbit_extract(g):
    """Reduced extraction: only the status keystream byte (c1) and the auth byte (c3)."""
    k = g.r16(0x206) & 3
    if k == 0:
        r14 = g.r16(0x23e)
        r12 = g.r16(0x248) ^ g.r16(0x232)
        r13 = g.r16(0x234)
    elif k == 1:
        r14 = g.r16(0x246)
        r12 = g.r16(0x250) ^ g.r16(0x23a)
        r13 = g.r16(0x23c)
    elif k == 2:
        r14 = g.r16(0x24e)
        r12 = g.r16(0x238) ^ g.r16(0x242)
        r13 = g.r16(0x244)
    else:
        r14 = g.r16(0x236)
        r12 = g.r16(0x240) ^ g.r16(0x24a)
        r13 = g.r16(0x24c)
    r13 ^= r14
    g.m[0x2c1] = r12 & 0xFF
    g.m[0x2c2] = (r12 >> 8) & 0xFF
    g.m[0x2c3] = r13 & 0xFF
    g.m[0x2c4] = (r13 >> 8) & 0xFF


def vivint_rabbit_reseed(g):
    """Full reseed: key setup, 4 rounds of next-state, counter remix, one more next-state, then extract."""
    g.w16(0x272, 0)
    g.w16(0x274, 0)
    vivint_rabbit_key_setup(g)
    for _ in range(4):
        vivint_rabbit_next_state(g)
    vivint_rabbit_counter_remix(g)
    vivint_rabbit_next_state(g)
    vivint_rabbit_extract(g)


def vivint_rabbit_begin(g, seed):
    g.m[:] = bytes(len(g.m))
    init = vivint_expand(seed)
    for i in range(8):
        g.w16(0x27a + 2 * i, init[i])


def vivint_rabbit_tick(g, counter):
    """Advances one transmit; returns the new counter and status-key (c1) byte."""
    counter = 0 if counter == 0xfff7 else (counter + 1) & _M16
    g.w16(0x206, counter)
    if counter % 12 == 0:
        vivint_rabbit_reseed(g)
    elif counter % 4 == 0:
        vivint_rabbit_next_state(g)
        vivint_rabbit_extract(g)
    else:
        vivint_rabbit_extract(g)
    return counter, g.m[0x2c1]


class VivintSeed:
    """``vivint_seed_t``: per-device decode state."""

    __slots__ = ("id", "seed", "gen", "counter", "last_c1", "has_last_c1")

    def __init__(self, id_, seed):
        self.id = id_
        self.seed = seed
        self.gen = VivintRabbit()
        self.counter = 0
        self.last_c1 = 0
        self.has_last_c1 = 0
        self.reset()

    def reset(self):
        vivint_rabbit_begin(self.gen, self.seed)
        self.counter = VIVINT_ENTRY_COUNTER
        self.has_last_c1 = 0


def vivint_seed_c1_at(s, target):
    """Returns the status-key byte at counter ``target``, or -1 if unreachable."""
    if s.has_last_c1 and target == s.counter:
        return s.last_c1
    if target < s.counter:
        s.reset()
    steps = 0
    while s.counter != target:
        s.counter, c1 = vivint_rabbit_tick(s.gen, s.counter)
        s.last_c1 = c1
        s.has_last_c1 = 1
        if s.counter == target:
            return c1
        steps += 1
        if steps > 0x10000:
            return -1
    return -1


def vivint_ctx_find(ctx, id_):
    if not ctx:
        return None
    for s in ctx.get("seeds", ()):
        if s.id == id_:
            return s
    return None


_SEED_RE = re.compile(r"\s*(\d+)-(\d+)=(?:0[xX])?([0-9a-fA-F]+)")


def vivint_create(args):
    """Parses a comma separated ``NNNN-NNNNNNN=hexseed`` list (the same TXID format this decoder prints), e.g.
    ``0019-0507610=05c9,0019-0507743=dda9``, and returns a decoder instance holding the seeds."""
    dev = get_devices(keys=["vivint"])[0]
    dev.decode_ctx = ctx = {"seeds": []}
    if not args:
        return dev
    for tok in args.split(","):
        if not tok:
            continue
        mt = _SEED_RE.match(tok)
        if mt and len(ctx["seeds"]) < VIVINT_MAX_SEEDS:
            p1, p2, seed = int(mt.group(1)), int(mt.group(2)), int(mt.group(3), 16)
            id_ = (((p1 & 0xfff) << 20) | (p2 & 0xfffff)) & _M32
            ctx["seeds"].append(VivintSeed(id_, seed & _M16))
    return dev


@device(key="vivint", name="Vivint Door/Window Sensor, V-DW21R-345/V-DW11-345", modulation=OOK_PULSE_MANCHESTER_ZEROBIT,
        short_width=150, long_width=0, reset_limit=300, create_fn=vivint_create, fields=_FIELDS)
def vivint_decode(decoder, bitbuffer):
    preamble_pattern = b"\xff\xe0"  # 12 bits of 0xFFFE

    if bitbuffer.num_rows != 1:
        return DECODE_ABORT_EARLY

    row = 0
    decoder.log_bitrow(2, "vivint_decode", bitbuffer.bb[row], bitbuffer.bits_per_row[row], "MSG")

    bitbuffer.invert()
    pos = bitbuffer.search(row, 0, preamble_pattern, 12) + 12
    len_ = bitbuffer.bits_per_row[row] - pos
    if len_ < VIVINT_MSG_BIT_LEN:
        decoder.logf(2, "vivint_decode", "Too short (%d bits after preamble)", len_)
        return DECODE_ABORT_LENGTH

    b = bytearray(VIVINT_MSG_BIT_LEN // 8 + 1)
    bitbuffer.extract_bytes(row, pos, b, VIVINT_MSG_BIT_LEN)
    decoder.log_bitrow(2, "vivint_decode", b, VIVINT_MSG_BIT_LEN, "MSG (inverted, aligned)")

    event_type = b[0]
    counter = (b[1] << 8) | b[2]
    flags = b[3]
    id_ = (b[4] << 24) | (b[5] << 16) | (b[6] << 8) | b[7]
    crc = (b[8] << 8) | b[9]

    if id_ == 0 or id_ == 0xffffffff:
        decoder.logf(2, "vivint_decode", "Id sanity check failed (%08x)", id_)
        return DECODE_FAIL_SANITY

    crc_valid = 0
    if event_type == 0xd0:
        if crc == crc16(b, 8, 0x8050, 0):
            crc_valid = 1
    else:
        b8_full = b[8]
        b[8] &= 0xF0
        crc_full = crc16(b, 9, 0x8050, 0)
        b[8] = b8_full
        check12 = crc_full >> 4
        stored12 = ((b8_full & 0x0F) << 8) | b[9]
        if check12 == stored12:
            crc_valid = 1

    if not crc_valid:
        decoder.logf(2, "vivint_decode", "CRC check failed")
        return DECODE_FAIL_MIC

    id_str = "%04u-%07u" % ((id_ >> 20) & 0xfff, id_ & 0xfffff)

    has_contact = 0
    contact_bit = 0  # External contact open/closed state
    tamper_bit = 0  # Case open tamper
    reed_bit = 0  # Primary use case for DW11
    alarm_bit = 0  # Unknown meaning for DW11, copied from honeywell.c
    battery_low_bit = 0  # Tested
    heartbeat_bit = 0  # Unknown meaning for DW11, copied from honeywell.c

    if event_type == 0x7a:
        s = vivint_ctx_find(decoder.decode_ctx, id_)
        if s:
            c1 = vivint_seed_c1_at(s, counter & _M16)
            if c1 >= 0:
                has_contact = 1
                # Extract DW11 event bits (CTRABHUU layout)
                contact_bit = 1 if (flags ^ c1) & 0x80 else 0
                tamper_bit = 1 if (flags ^ c1) & 0x40 else 0
                reed_bit = 1 if (flags ^ c1) & 0x20 else 0
                alarm_bit = 1 if (flags ^ c1) & 0x10 else 0
                battery_low_bit = 1 if (flags ^ c1) & 0x08 else 0
                heartbeat_bit = 1 if (flags ^ c1) & 0x04 else 0

    payload = ""
    if not has_contact:
        payload = "".join("%02x" % b[i] for i in range(10))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Vivint-Security",
        "id", "", DATA_STRING, id_str,
        "counter", "", DATA_FORMAT, "%04x", DATA_INT, counter,
        "flags", "", DATA_FORMAT, "%02x", DATA_INT, flags,
        "event_type", "", DATA_FORMAT, "%02x", DATA_INT, event_type,
        "state", "", DATA_COND, has_contact, DATA_STRING, "open" if contact_bit else "closed",
        "contact_open", "", DATA_COND, has_contact, DATA_INT, contact_bit,
        "tamper", "", DATA_COND, has_contact, DATA_INT, tamper_bit,
        "reed", "", DATA_COND, has_contact, DATA_INT, reed_bit,
        "alarm", "", DATA_COND, has_contact, DATA_INT, alarm_bit,
        "battery_low", "Battery", DATA_COND, has_contact, DATA_INT, battery_low_bit,
        "heartbeat", "", DATA_COND, has_contact, DATA_INT, heartbeat_bit,
        "data", "", DATA_COND, not has_contact, DATA_STRING, payload,
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
