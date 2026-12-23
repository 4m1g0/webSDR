"""Security+ 2.0 rolling code.

Ported from rtl_433 src/devices/secplus_v2.c (GPL-2.0-or-later), Copyright (C) 2020 Peter Shipley
<peter.shipley@gmail.com>, based on code by Clayton Smith https://github.com/argilo/secplus.

Stateful and time-based: the protocol transmits two packets ~10 ms apart; each half is cached (in
``decoder.decode_ctx``) until the other arrives (800 ms timeout). 310, 315 and 390 MHz. Described in US patent
application US20110317835A1. Flex equivalent:
``-X "n=vI3,m=OOK_PCM,s=230,l=230,t=40,r=10000,g=7400,match={24}0xaaaa9560"``.

Layout: ``AA BB OOOO IIII X*30`` (payload type, FrameID, order indicator, inversion indicator, 30 interleaved data
bits split into three 10 bit parts p0 p1 p2 which are selectively inverted and reordered).
"""
import time

from ..bit_util import reverse32, u32
from ..bitbuffer import BitBuffer
from ..constants import DATA_INT, DATA_STRING, DECODE_FAIL_SANITY, OOK_PULSE_PCM
from ..output import data_make
from ..registry import device

#: wall clock used for the cache age (seconds); tests may replace it
_clock = time.monotonic

PREAMBLE = bytes([0xaa, 0xaa, 0x95, 0x60])
PREAMBLE_LEN = 28

SECPLUS_V2_CACHE_TIMEOUT = 0.8  # 800ms max between halves


def secplus_v2_decode_v2_half(decoder, bits, roll_array, fixed_p):
    """Decode one half; fills ``roll_array`` (trinary values) and ``fixed_p`` (a BitBuffer with 20 bits).
    Returns 0 on success, 1 or 2 on failure (fixed_p untouched)."""
    fn = "secplus_v2_decode_v2_half"
    start_pos = 2
    buffy = bytearray(10)

    part_id = bits.bb[0][0] >> 6

    decoder.log_bitrow(1, fn, bits.bb[0], bits.bits_per_row[0], "")

    bits.extract_bytes(0, start_pos, buffy, 2)
    start_pos += 2

    bits.extract_bytes(0, start_pos, buffy, 8)
    start_pos += 8
    order = buffy[0] >> 4

    invert = buffy[0] & 0x0f

    bits.extract_bytes(0, start_pos, buffy, 30)

    # copy 30 bits of data into 32bit int then shift >> 2
    x = (buffy[0] << 24) | (buffy[1] << 16) | (buffy[2] << 8) | buffy[3]
    x >>= 2

    # using short to store 10bit values
    p0 = p1 = p2 = 0

    # sort 30 bits of interleaved data into three 10 bit buffers
    for i in range(10):
        p2 ^= (x & 0x00000001) << i  # 9-
        x >>= 1
        p1 ^= (x & 0x00000001) << i
        x >>= 1
        p0 ^= (x & 0x00000001) << i
        x >>= 1

    # selectively invert buffers
    if invert == 0x00:  # (True, True, False)
        p0 = ~p0 & 0x03FF
        p1 = ~p1 & 0x03FF
    elif invert == 0x01:  # (False, True, False)
        p1 = ~p1 & 0x03FF
    elif invert == 0x02:  # (False, False, True)
        p2 = ~p2 & 0x03FF
    elif invert == 0x04:  # (True, True, True)
        p0 = ~p0 & 0x03FF
        p1 = ~p1 & 0x03FF
        p2 = ~p2 & 0x03FF
    elif invert in (0x05, 0x0a):  # (True, False, True)
        p0 = ~p0 & 0x03FF
        p2 = ~p2 & 0x03FF
    elif invert == 0x06:  # (False, True, True)
        p1 = ~p1 & 0x03FF
        p2 = ~p2 & 0x03FF
    elif invert == 0x08:  # (True, False, False)
        p0 = ~p0 & 0x03FF
    elif invert == 0x09:  # (False, False, False)
        pass
    else:
        decoder.log(1, fn, "Invert FAIL")
        return 1

    a, b, c = p0, p1, p2

    # selectively reorder buffers
    if order in (0x06, 0x09):  # 2, 1, 0
        p2 = a
        p1 = b
        p0 = c
    elif order in (0x08, 0x04):  # 1, 2, 0
        p1 = a
        p2 = b
        p0 = c
    elif order == 0x01:  # 2, 0, 1
        p2 = a
        p0 = b
        p1 = c
    elif order == 0x00:  # 0, 2, 1
        p0 = a
        p2 = b
        p1 = c
    elif order == 0x05:  # 1, 0, 2
        p1 = a
        p0 = b
        p2 = c
    elif order in (0x02, 0x0A):  # 0, 1, 2
        p0 = a
        p1 = b
        p2 = c
    else:
        decoder.log(1, fn, "Order FAIL")
        return 2

    bits.extract_bytes(0, 4, buffy, 8)
    x = buffy[0]
    k = 0
    for i in range(6, -1, -2):
        roll_array[k] = (x >> i) & 0x03
        k += 1

    # assemble binary bits into trinary
    x = p2
    for i in range(8, -1, -2):
        roll_array[k] = (x >> i) & 0x03
        k += 1

    decoder.logf(1, fn, "roll_array : (%d) %d %d %d %d %d %d %d %d %d", part_id, *roll_array[:9])

    # SANITY check trinary values, 00/01/10 are valid, 11 is not
    for i in range(9):
        if roll_array[i] == 3:
            decoder.log(0, fn, "roll_array val FAIL")
            return 1  # DECODE_FAIL_SANITY

    # fixed_p = p0 + p1
    for i in range(9, -1, -1):
        fixed_p.add_bit((p0 >> i) & 0x01)
    for i in range(9, -1, -1):
        fixed_p.add_bit((p1 >> i) & 0x01)

    return 0


@device(key="secplus_v2", name="Security+ 2.0 (Keyfob)", modulation=OOK_PULSE_PCM, short_width=250, long_width=250,
        tolerance=50, gap_limit=1500, reset_limit=9000,
        fields=["model", "id", "rolling", "fixed", "button_id", "remote_id"])
def secplus_v2_callback(decoder, bitbuffer):
    fn = "secplus_v2_callback"
    ctx = decoder.decode_ctx
    if ctx is None:
        ctx = decoder.decode_ctx = {}
    if not ctx:
        ctx.update(cached_fixed_1=None, cached_rolling_1=bytearray(16), cached_fixed_2=None,
                   cached_rolling_2=bytearray(16), have_1=0, have_2=0, tv=None)

    bits = BitBuffer()

    fixed_1 = BitBuffer()
    rolling_1 = bytearray(16)

    fixed_2 = BitBuffer()
    rolling_2 = bytearray(16)

    for row in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[row] < 110:
            continue

        search_index = bitbuffer.search(row, 0, PREAMBLE, PREAMBLE_LEN)

        if search_index >= bitbuffer.bits_per_row[row]:
            break

        bits.clear()
        bitbuffer.manchester_decode(row, search_index + 26, bits, 80)
        if bits.bits_per_row[0] < 42:
            continue  # DECODE_ABORT_LENGTH

        decoder.log_bitrow(1, fn, bits.bb[0], bits.bits_per_row[0], "manchester decoded")

        # valid = 0X00XXXX: 1st 3rd and 4th bits should always be 0
        if bits.bb[0][0] & 0xB0:
            continue  # DECODE_FAIL_SANITY

        # 2nd bit indicates which half of the data
        if bits.bb[0][0] & 0xC0:
            decoder.log(1, fn, "Set 2")
            secplus_v2_decode_v2_half(decoder, bits, rolling_2, fixed_2)
        else:
            decoder.log(1, fn, "Set 1")
            secplus_v2_decode_v2_half(decoder, bits, rolling_1, fixed_1)

        # break if we've received both halves
        if fixed_1.bits_per_row[0] > 1 and fixed_2.bits_per_row[0] > 1:
            break

    # Check if we got both halves in this invocation
    if fixed_1.bits_per_row[0] > 1 and fixed_2.bits_per_row[0] > 1:
        # Got both halves; also clear cache since we have a complete message
        ctx["have_1"] = 0
        ctx["have_2"] = 0
        ctx["tv"] = None
    else:
        # Only got one half - cache it and wait for the other
        cur = _clock()

        if fixed_1.bits_per_row[0] > 1:
            ctx["cached_fixed_1"] = fixed_1.copy()
            ctx["cached_rolling_1"] = bytearray(rolling_1)
            ctx["have_1"] = 1
            ctx["tv"] = cur
            decoder.log(1, fn, "Cached Set 1, waiting for Set 2")
        if fixed_2.bits_per_row[0] > 1:
            ctx["cached_fixed_2"] = fixed_2.copy()
            ctx["cached_rolling_2"] = bytearray(rolling_2)
            ctx["have_2"] = 1
            ctx["tv"] = cur
            decoder.log(1, fn, "Cached Set 2, waiting for Set 1")

        # Check if the other half is in the cache
        if ctx["have_1"] and ctx["have_2"]:
            age = cur - ctx["tv"]
            if 0 <= age < SECPLUS_V2_CACHE_TIMEOUT:
                # Use cached halves
                fixed_1 = ctx["cached_fixed_1"].copy()
                rolling_1 = bytearray(ctx["cached_rolling_1"])
                fixed_2 = ctx["cached_fixed_2"].copy()
                rolling_2 = bytearray(ctx["cached_rolling_2"])
                ctx["have_1"] = 0
                ctx["have_2"] = 0
                ctx["tv"] = None
                decoder.log(1, fn, "Combined cached halves")
            else:
                # Cache too old, discard
                ctx["have_1"] = 0
                ctx["have_2"] = 0
                ctx["tv"] = None
                decoder.log(1, fn, "Cache expired")
                return DECODE_FAIL_SANITY
        else:
            return DECODE_FAIL_SANITY  # waiting for other half

    # At this point we have both halves
    if fixed_1.bits_per_row[0] == 0 or fixed_2.bits_per_row[0] == 0:
        return DECODE_FAIL_SANITY

    # Assemble rolling_1[] and rolling_2[] into rolling_digits[]
    rolling_digits = [rolling_2[8], rolling_1[8]]
    rolling_digits += [rolling_2[i] for i in range(4, 8)]
    rolling_digits += [rolling_1[i] for i in range(4, 8)]
    rolling_digits += [rolling_2[i] for i in range(4)]
    rolling_digits += [rolling_1[i] for i in range(4)]

    # compute rolling_total from rolling_digits[]
    rolling_temp = 0
    for i in range(18):
        rolling_temp = u32(rolling_temp * 3 + rolling_digits[i])

    # Max value = 2^28 (268435456)
    if rolling_temp >= 0x10000000:
        return DECODE_FAIL_SANITY

    # value is 28 bits thus need to shift over 4 bit
    rolling_total = reverse32(rolling_temp)
    rolling_total = rolling_total >> 4

    # Assemble "fixed" data part
    fixed_total = 0
    bb = fixed_1.bb[0]
    fixed_total ^= bb[0] << 32
    fixed_total ^= bb[1] << 24
    fixed_total ^= bb[2] << 16

    bb = fixed_2.bb[0]
    fixed_total ^= bb[0] << 12
    fixed_total ^= bb[1] << 4
    fixed_total ^= (bb[2] >> 4) & 0x0f

    # rolling_total is a 28 bit unsigned number, fixed_total is 40 bit
    fixed_str = "%d" % fixed_total
    rolling_str = "%u" % rolling_total

    decoder.output_data(data_make(
        "model", "Model", DATA_STRING, "Secplus-v2",
        "id", "", DATA_INT, fixed_total & 0xffffffff,
        "button_id", "Button-ID", DATA_INT, fixed_total >> 32,
        "remote_id", "Remote-ID", DATA_INT, fixed_total & 0xffffffff,
        "fixed", "Fixed_Code", DATA_STRING, fixed_str,
        "rolling", "Rolling_Code", DATA_STRING, rolling_str))
    return 1
