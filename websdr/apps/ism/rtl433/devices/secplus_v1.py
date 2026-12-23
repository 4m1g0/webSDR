"""Security+ 1.0 rolling code.

Ported from rtl_433 src/devices/secplus_v1.c (GPL-2.0-or-later), Copyright (C) 2020 Peter Shipley
<peter.shipley@gmail.com>, based on code by Clayton Smith https://github.com/argilo/secplus.

Stateful and time-based: the protocol transmits two packets per button press; the first half is cached (in
``decoder.decode_ctx``) until the second arrives, the cache expires after 800 ms. Frequencies 310, 315 and 390 MHz;
described in US patent application US6980655B2. Flex equivalent: ``-X "n=v1,m=OOK_PCM,s=500,l=500,t=40,r=10000,g=7400"``.
"""
import time

from ..bit_util import reverse32, s32, u32
from ..constants import DATA_COND, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY, DECODE_ABORT_LENGTH, OOK_PULSE_PCM
from ..output import data_make
from ..registry import device

#: wall clock used for the cache age (seconds); tests may replace it
_clock = time.monotonic

# max age for cache in seconds
CACHE_MAX_AGE = 0.8

PREAMBLE_1 = bytes([0x02])
PREAMBLE_2 = bytes([0x07])


def secplus_v1_decode_v1_half(decoder, bits, result):
    """Decode transmitted binary into trinary data (number of '1' in a group: 1 -> 0, 2 -> 1, 3 -> 2) into
    ``result`` (44 bytes worst case); returns the first trinary value, or -1 (DECODE_FAIL_SANITY) on error."""
    r = 0
    x = 0

    for i in range(11):
        for j in range(8):
            k = (bits[i] << j) & 0x80
            if k:
                x += 1
            else:
                if x == 0:
                    continue
                elif x == 1:
                    result[r] = 0
                    r += 1
                elif x == 2:
                    result[r] = 1
                    r += 1
                elif x == 3:
                    result[r] = 2
                    r += 1
                else:  # x > 3
                    decoder.logf(1, "secplus_v1_decode_v1_half", "Error x == %d", x)
                    return -1  # DECODE_FAIL_SANITY
                x = 0

    return result[0]


def find_next(bitbuffer, cur_index):
    """Find index of next bursts/packets in bitbuffer. The transmissions do not have a magic number or preamble;
    they all start with a '0' or a '2' represented at 0001. and 0111."""
    b0 = bitbuffer.bb[0][0]
    if cur_index == 0 and ((b0 & 0xf0) == 0x10 or (b0 & 0xf0) == 0x70):
        return 0

    if cur_index == 0 and ((b0 & 0xE0) == 0xe0 or (b0 & 0xc0) == 0x80):
        return 0

    search_index_1 = bitbuffer.search(0, cur_index, PREAMBLE_1, 8)
    search_index_1 += 3

    search_index_2 = bitbuffer.search(0, cur_index, PREAMBLE_2, 8)
    search_index_2 += 3

    # return first match in buffer
    return search_index_1 if search_index_1 < search_index_2 else search_index_2


@device(key="secplus_v1", name="Security+ (Keyfob)", modulation=OOK_PULSE_PCM, short_width=500, long_width=500,
        tolerance=20, gap_limit=15000, reset_limit=80000,
        fields=["model", "id", "id0", "id1", "switch_id", "pad_id", "pin", "remote_id", "button_id", "fixed",
                "rolling"])
def secplus_v1_callback(decoder, bitbuffer):
    fn = "secplus_v1_callback"
    ctx = decoder.decode_ctx
    if ctx is None:
        ctx = decoder.decode_ctx = {}
    cached_result = ctx.setdefault("cached_result", bytearray(24))

    result_1 = bytearray(24)
    result_2 = bytearray(24)
    status = 0

    # the max of 130 is just a guess
    if bitbuffer.bits_per_row[0] < 84 or bitbuffer.bits_per_row[0] > 130:
        return DECODE_ABORT_LENGTH

    decoder.logf(1, fn, "num rows = %u len %u", bitbuffer.num_rows, bitbuffer.bits_per_row[0])

    search_index = 0
    while search_index < bitbuffer.bits_per_row[0] and status == 0:
        buffy = bytearray(44)  # actually we expect 22 bytes on valid decode
        buffi = bytearray(11)

        search_index = find_next(bitbuffer, search_index)

        decoder.logf(2, fn, "find_next return : bits_per_row - search_index = %d",
                     bitbuffer.bits_per_row[0] - search_index)

        # nothing found
        if search_index == -1 or (search_index + 84) > bitbuffer.bits_per_row[0]:
            break

        bitbuffer.extract_bytes(0, search_index, buffi, 84)

        dr = secplus_v1_decode_v1_half(decoder, buffi, buffy)

        if dr < 0 or dr == 1:
            search_index += 4
            continue
        elif dr == 0:
            result_1[:22] = buffy[:22]
            status ^= 0x001
            search_index += 88
        elif dr == 2:
            result_2[:22] = buffy[:22]
            status ^= 0x002
            search_index += 88

        # this should not happen
        if status == 3:
            break

    decoder.logf(2, fn, "exited  loop status = %02X", status)

    # if we have both parts, move on and report data; if have only one part cache it for later.
    # if we have no parts, quit
    if status == 0:
        return DECODE_ABORT_LENGTH  # found nothing (-1)

    # is there data in cache?
    cached_time = ctx.get("cached_time")
    if cached_time is not None:
        age = _clock() - cached_time
        decoder.logf(2, fn, "res %12d %8d", int(age), int((age % 1) * 1e6))

        # is the data not expired
        if 0 <= age < CACHE_MAX_AGE:
            # if we have part 2 AND part 1 cached
            if status == 2 and cached_result[0] == 0:
                result_1[:21] = cached_result[:21]
                status = 3
                decoder.log(1, fn, "Load cache  part 1")
            # if we have part 1 AND part 2 cached
            elif status == 1 and cached_result[0] == 2:
                result_2[:21] = cached_result[:21]
                status = 3
                decoder.log(1, fn, "Load cache  part 2")

        # clear cache because it is expired or used
        cached_result[:] = bytes(len(cached_result))
        ctx["cached_time"] = None

    if status == 1:
        ctx["cached_time"] = _clock()
        cached_result[:21] = result_1[:21]
        decoder.log(1, fn, "caching part 1")
        return DECODE_ABORT_EARLY  # found only 1st part (-2)
    elif status == 2:
        ctx["cached_time"] = _clock()
        cached_result[:21] = result_2[:21]
        decoder.log(1, fn, "caching part 2")
        return DECODE_ABORT_EARLY  # found only 2nd part (-2)
    elif status == 3:
        pass
    else:
        return DECODE_ABORT_LENGTH  # should never get here

    # We have received both packets, stored in result_1 & result_2: generate rolling_temp & fixed from the trinary data
    rolling_temp = 0  # uint32_t
    fixed = 0  # uint32_t, max 3^20 (~32 bits)

    for res_all in (result_1, result_2):
        res = res_all[1:]
        acc = 0  # uint32_t
        for i in range(0, 20, 2):
            digit = res[i]
            rolling_temp = u32(rolling_temp * 3 + digit)
            acc = u32(acc + digit)

            digit = u32(60 + res[i + 1] - acc) % 3  # unsigned arithmetic like in C
            fixed = u32(fixed * 3 + digit)
            acc = u32(acc + digit)

    rolling = reverse32(rolling_temp)

    # we now have values for rolling & fixed; next we extract status info stored in the value for 'fixed'
    switch_id = fixed % 3
    id0 = (fixed // 3) % 3
    id1 = (fixed // 9) % 3
    pad_id = 0
    pin = 0
    pin_s = ""

    remote_id = 0
    button = ""

    if id1 == 0:
        # pad_id = (fixed // 3**3) % (3**7)
        pad_id = (fixed // 27) % 2187
        id_ = pad_id
        # pin = (fixed // 3**10) % (3**9)
        pin = (fixed // 59049) % 19683

        if 0 <= pin <= 9999:
            pin_s = "%04d" % pin
        elif 10000 <= pin <= 11029:
            pin_s += "enter"

        # pin_suffix = (fixed // 3**19) % 3
        pin_suffix = (fixed // 1162261467) % 3

        if pin_suffix == 1:
            pin_s += "#"
        elif pin_suffix == 2:
            pin_s += "*"
    else:
        sf = s32(fixed)  # (int)fixed / 27: signed division truncating toward zero
        remote_id = int(sf / 27) if abs(sf) < (1 << 52) else sf // 27
        id_ = remote_id
        if switch_id == 1:
            button = "left"
        elif switch_id == 0:
            button = "middle"
        elif switch_id == 2:
            button = "right"

    rolling_str = "%u" % rolling
    fixed_str = "%u" % fixed

    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Secplus-v1",
        "id", "", DATA_INT, id_,
        "id0", "ID_0", DATA_INT, id0,
        "id1", "ID_1", DATA_INT, id1,
        "switch_id", "Switch-ID", DATA_INT, switch_id,
        "pad_id", "Pad-ID", DATA_COND, pad_id, DATA_INT, pad_id,
        "pin", "Pin", DATA_COND, pin, DATA_STRING, pin_s,
        "remote_id", "Remote-ID", DATA_COND, remote_id, DATA_INT, remote_id,
        "button_id", "Button-ID", DATA_COND, remote_id, DATA_STRING, button,
        "fixed", "Fixed_Code", DATA_STRING, fixed_str,
        "rolling", "Rolling_Code", DATA_STRING, rolling_str))
    return 1
