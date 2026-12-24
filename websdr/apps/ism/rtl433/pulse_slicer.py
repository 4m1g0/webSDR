"""Pulse slicers: pulse trains -> bit buffers -> decoder, ported from rtl_433 src/pulse_slicer.c.

Ported from rtl_433 (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark.

Every ``pulse_slicer_*(pulses, device)`` takes a ``PulseData`` and a ``Device`` (timings in us, converted to samples
with the same float32 arithmetic as C), fills a ``BitBuffer`` exactly like rtl_433 (same tolerance / reset / gap
semantics), calls the device decoder through ``Device.account`` for every complete message and returns the number of
decoded messages. Events are appended to ``device.events``.
"""
from __future__ import annotations

import struct
from ctypes import byref, c_float, c_int32, c_int64
from functools import lru_cache

import numpy as np

from websdr import native

from .bitbuffer import BitBuffer
from .constants import (BITBUF_ROWS, FSK_PULSE_MANCHESTER_ZEROBIT, FSK_PULSE_PCM, FSK_PULSE_PWM, OOK_PULSE_DMC,
                        OOK_PULSE_MANCHESTER_ZEROBIT, OOK_PULSE_NRZS, OOK_PULSE_PCM, OOK_PULSE_PIWM_DC,
                        OOK_PULSE_PIWM_RAW, OOK_PULSE_PPM, OOK_PULSE_PWM, OOK_PULSE_PWM_OSV1, OOK_PULSE_RZI)

__all__ = ["pulse_slicer_pcm", "pulse_slicer_ppm", "pulse_slicer_pwm", "pulse_slicer_manchester_zerobit",
           "pulse_slicer_dmc", "pulse_slicer_piwm_raw", "pulse_slicer_piwm_dc", "pulse_slicer_nrzs",
           "pulse_slicer_osv1", "pulse_slicer_rzi", "pulse_slicer_string", "SLICERS", "slice", "OOK_MODULATIONS",
           "FSK_MODULATIONS"]

_INT_MAX = 2147483647
_F = struct.Struct("f")
_SYNCS, _HEAD = 2 + BITBUF_ROWS, 2 + 2 * BITBUF_ROWS           # ``struct bits`` in ism.c: where syncs starts, and its size, in ints


def _f32(x: float) -> float:
    return _F.unpack(_F.pack(x))[0]


def _timing(device, pulses):
    """Convert the device timings (us) to samples like the head of every C slicer.

    Returns ``(s_short, s_long, s_reset, s_gap, s_sync, s_tolerance)`` or ``None`` if a non-zero timing rounds to
    zero at this sample rate ("sample rate too low for protocol")."""
    return _samples(pulses.sample_rate, device.short_width, device.long_width, device.reset_limit, device.gap_limit, device.sync_width,
                    device.tolerance)


@lru_cache(4096)
def _samples(sample_rate, *widths):
    spu = _f32(sample_rate / 1.0e6)
    out = tuple(int(_f32(_f32(w) * spu)) for w in widths)
    return None if any(w > 0 and n <= 0 for w, n in zip(widths, out)) else out


class Train:
    """The pulses and gaps of a pulse train as C arrays, for the slicers of websdr/native/ism.c."""

    def __init__(self, pulses) -> None:
        self.num = len(pulses.pulse)
        self._a = np.array([pulses.pulse, pulses.gap], dtype=np.int32)
        self.pulse = self._a.ctypes.data
        self.gap = self.pulse + 4 * self.num


def _messages(cut, device) -> int:
    """Run a C slicer: the decoder gets every message as it is completed.  ``cut(position, bits, bytes)``."""
    bits, head, pos, events, last = BitBuffer(), (c_int32 * _HEAD)(), (c_int64 * 1)(), 0, 0
    at, where, account = byref(pos), byref(head), device.account
    while cut(at, where, bits.address):
        n = bits.num_rows = head[0]
        bits.free_row = head[1]
        k = max(n, last)                        # the other rows are empty, in this message and in the last one
        bits.bits_per_row[:k], bits.syncs_before_row[:k] = head[2:2 + k], head[_SYNCS:_SYNCS + k]
        last = k
        events += account(bits)
        if bits.num_rows > last:                               # a decoder may add rows
            last = bits.num_rows
    return events


def _account(device, bits: BitBuffer) -> int:
    """``account_event``: run the decoder, then always reset the bitbuffer."""
    ret = device.account(bits)
    bits.clear()
    return ret


def pulse_slicer_pcm(pulses, device) -> int:
    """PCM / RZ: pulses are 1 bits (NRZ: a run of ``round(width / bit)`` ones), gaps are runs of zeros."""
    t = _timing(device, pulses)
    if t is None:
        return 0
    s_short, s_long, s_reset, s_gap, s_sync, s_tolerance = t
    pulse, gap = pulses.pulse, pulses.gap
    num = len(pulse)
    spu = _f32(pulses.sample_rate / 1.0e6)
    f_short = _f32(1.0 / _f32(device.short_width * spu)) if device.short_width > 0.0 else 0.0
    f_long = _f32(1.0 / _f32(device.long_width * spu)) if device.long_width > 0.0 else 0.0

    events = 0
    bits = BitBuffer()

    gap_limit = s_gap if s_gap else s_reset
    if s_long == 0:
        return 0
    max_zeros = gap_limit // s_long
    if s_tolerance <= 0:
        s_tolerance = s_long // 4  # default tolerance is +-25% of a bit period

    lib = native.get("ism")
    if lib and num:
        c = pulses.train or Train(pulses)
        w, f = (c_int64 * 5)(s_short, s_long, s_reset, s_gap, s_tolerance), (c_float * 2)(f_short, f_long)
        lib.ism_pcm_tune(c.pulse, c.gap, num, w, f)
        return _messages(lambda pos, *b: lib.ism_pcm(c.pulse, c.gap, num, pos, w, f, *b), device)

    # if there is a run of bit-wide toggles (preamble) tune the bit period
    min_count = 12 if s_short == s_long else 4
    preamble_len = 0
    # RZ
    n = 0
    while s_short != s_long and n < num:
        lwidth = 0
        swidth = 0
        count = 0
        while (n < num and s_short - s_tolerance <= pulse[n] <= s_short + s_tolerance
               and s_long - s_tolerance <= pulse[n] + gap[n] <= s_long + s_tolerance):
            swidth += pulse[n]
            lwidth += pulse[n] + gap[n]
            count += 1
            n += 1
        # require at least min_count bits preamble
        if count >= min_count:
            f_long = _f32(count / lwidth)
            f_short = _f32(count / swidth)
            min_count = count
            preamble_len = count
        n += 1
    # RZ bits within tolerance anywhere
    rzs_width = rzl_width = rz_count = 0
    if preamble_len == 0 and s_short != s_long:
        for n in range(num):
            if (s_short - s_tolerance <= pulse[n] <= s_short + s_tolerance
                    and s_long - s_tolerance <= pulse[n] + gap[n] <= s_long + s_tolerance):
                rzs_width += pulse[n]
                rzl_width += pulse[n] + gap[n]
                rz_count += 1
    # require at least 8 bits measured
    if rz_count > 8:
        f_long = _f32(rz_count / rzl_width)
        f_short = _f32(rz_count / rzs_width)
    # NRZ
    n = 0
    while s_short == s_long and n < num:
        width = 0
        count = 0
        while (n < num and int(_f32(pulse[n] * f_short) + 0.5) == 1 and int(_f32(gap[n] * f_long) + 0.5) == 1):
            width += pulse[n] + gap[n]
            count += 2
            n += 1
        # require at least min_count full bits preamble
        if count >= min_count:
            # the first and last pairs are distorted by the start transient and the sync, exclude them
            est_width = width
            est_count = count
            if count >= 16:
                est_width -= pulse[n - count // 2] + gap[n - count // 2]
                est_width -= pulse[n - 1] + gap[n - 1]
                est_count -= 4
            f_short = f_long = _f32(est_count / est_width)
            min_count = count
            preamble_len = count
        n += 1
    # NRZ pulse/gap of len 1 or 2 within tolerance anywhere
    nrz_width = nrz_count = 0
    if preamble_len == 0 and s_short == s_long:
        for n in range(num):
            if s_short - s_tolerance <= pulse[n] <= s_short + s_tolerance:
                nrz_width += pulse[n]
                nrz_count += 1
            if 2 * s_short - s_tolerance <= pulse[n] <= 2 * s_short + s_tolerance:
                nrz_width += pulse[n]
                nrz_count += 2
            if s_long - s_tolerance <= gap[n] <= s_long + s_tolerance:
                nrz_width += gap[n]
                nrz_count += 1
            if 2 * s_long - s_tolerance <= gap[n] <= 2 * s_long + s_tolerance:
                nrz_width += gap[n]
                nrz_count += 2
    # require at least 10 bits measured
    if nrz_count > 20:
        f_short = f_long = _f32(nrz_count / nrz_width)

    for n in range(num):
        # number of high bit periods for NRZ coding, where bits may not be separated
        highs = int(_f32(_f32(pulse[n] * f_short) + 0.5))
        # number of low bit periods in the current gap length (rounded), for RZ subtract the nominal bit-gap
        lows = int(_f32(_f32((gap[n] + s_short - s_long) * f_long) + 0.5))

        # add run of ones (1 for RZ, many for NRZ)
        for _ in range(highs):
            bits.add_bit(1)
        # add run of zeros, handle possibly negative "lows" gracefully
        lows = min(lows, max_zeros)  # don't overflow at end of message
        for _ in range(lows):
            bits.add_bit(0)

        # validate data
        if s_short != s_long and abs(pulse[n] - s_short) > s_tolerance:  # RZ: pulse must be within tolerance
            bits.clear()  # data is corrupt
        # check for new packet in multipacket
        elif gap_limit < gap[n] <= s_reset:
            bits.add_row()
        # end of message?
        if (n == num - 1 or gap[n] > s_reset) and (bits.bits_per_row[0] > 0 or bits.num_rows > 1):
            events += _account(device, bits)
    return events


def pulse_slicer_ppm(pulses, device) -> int:
    """PPM: the gap after the pulse carries the bit, short gap = 0, long gap = 1 (optional sync gap)."""
    t = _timing(device, pulses)
    if t is None:
        return 0
    s_short, s_long, s_reset, s_gap, s_sync, s_tolerance = t
    pulse, gap = pulses.pulse, pulses.gap
    num = len(pulse)
    events = 0
    bits = BitBuffer()

    sync_l = sync_u = 0
    if s_tolerance > 0:
        zero_l = s_short - s_tolerance
        zero_u = s_short + s_tolerance
        one_l = s_long - s_tolerance
        one_u = s_long + s_tolerance
        if s_sync > 0:
            sync_l = s_sync - s_tolerance
            sync_u = s_sync + s_tolerance
    else:
        # no sync, short=0, long=1
        zero_l = 0
        zero_u = (s_short + s_long) // 2 + 1
        one_l = zero_u - 1
        one_u = s_gap if s_gap else s_reset

    lib = native.get("ism")
    if lib and num:
        c = pulses.train or Train(pulses)
        w = (c_int64 * 7)(zero_l, zero_u, one_l, one_u, sync_l, sync_u, s_reset)
        return _messages(lambda pos, *b: lib.ism_ppm(c.gap, num, pos, w, *b), device)

    for n in range(num):
        g = gap[n]
        if zero_l < g < zero_u:
            bits.add_bit(0)  # short gap
        elif one_l < g < one_u:
            bits.add_bit(1)  # long gap
        elif sync_l < g < sync_u:
            bits.add_sync()  # sync gap
        # check for new packet in multipacket
        elif g < s_reset:
            bits.add_row()
        # end of message?
        if (n == num - 1 or g >= s_reset) and (bits.bits_per_row[0] > 0 or bits.num_rows > 1):
            events += _account(device, bits)
    return events


def pulse_slicer_pwm(pulses, device) -> int:
    """PWM: the pulse width carries the bit, short = 1, long = 0 (optional sync pulse)."""
    t = _timing(device, pulses)
    if t is None:
        return 0
    s_short, s_long, s_reset, s_gap, s_sync, s_tolerance = t
    pulse, gap = pulses.pulse, pulses.gap
    num = len(pulse)
    events = 0
    bits = BitBuffer()

    sync_l = sync_u = 0
    if s_tolerance > 0:
        one_l = s_short - s_tolerance
        one_u = s_short + s_tolerance
        zero_l = s_long - s_tolerance
        zero_u = s_long + s_tolerance
        if s_sync > 0:
            sync_l = s_sync - s_tolerance
            sync_u = s_sync + s_tolerance
    elif s_sync <= 0:
        # no sync, short=1, long=0
        one_l = 0
        one_u = (s_short + s_long) // 2 + 1
        zero_l = one_u - 1
        zero_u = _INT_MAX
    elif s_sync < s_short:
        # short=sync, middle=1, long=0
        sync_l = 0
        sync_u = (s_sync + s_short) // 2 + 1
        one_l = sync_u - 1
        one_u = (s_short + s_long) // 2 + 1
        zero_l = one_u - 1
        zero_u = _INT_MAX
    elif s_sync < s_long:
        # short=1, middle=sync, long=0
        one_l = 0
        one_u = (s_short + s_sync) // 2 + 1
        sync_l = one_u - 1
        sync_u = (s_sync + s_long) // 2 + 1
        zero_l = sync_u - 1
        zero_u = _INT_MAX
    else:
        # short=1, middle=0, long=sync
        one_l = 0
        one_u = (s_short + s_long) // 2 + 1
        zero_l = one_u - 1
        zero_u = (s_long + s_sync) // 2 + 1
        sync_l = zero_u - 1
        sync_u = _INT_MAX

    lib = native.get("ism")
    if lib and num:
        c = pulses.train or Train(pulses)
        w = (c_int64 * 8)(one_l, one_u, zero_l, zero_u, sync_l, sync_u, s_reset, s_gap)
        return _messages(lambda pos, *b: lib.ism_pwm(c.pulse, c.gap, num, pos, w, *b), device)

    for n in range(num):
        p = pulse[n]
        if one_l < p < one_u:
            bits.add_bit(1)  # 'short' 1 pulse
        elif zero_l < p < zero_u:
            bits.add_bit(0)  # 'long' 0 pulse
        elif sync_l < p < sync_u:
            bits.add_sync()  # sync pulse
        elif p <= one_l:
            pass  # ignore spurious short pulses
        else:
            bits.add_row()  # pulse outside specified timing

        # end of message?
        if (n == num - 1 or gap[n] > s_reset) and bits.num_rows > 0:
            events += _account(device, bits)
        elif s_gap > 0 and gap[n] > s_gap and bits.num_rows > 0 and bits.bits_per_row[bits.num_rows - 1] > 0:
            bits.add_row()  # new packet in multipacket
    return events


def pulse_slicer_manchester_zerobit(pulses, device) -> int:
    """Manchester with a hardcoded leading zero bit (Oregon Scientific): rising edge = 0, falling edge = 1."""
    t = _timing(device, pulses)
    if t is None:
        return 0
    s_short, s_long, s_reset, s_gap, s_sync, s_tolerance = t
    pulse, gap = pulses.pulse, pulses.gap
    num = len(pulse)
    events = 0
    time_since_last = 0
    lib = native.get("ism")
    if lib and num:
        c = pulses.train or Train(pulses)
        w = (c_int64 * 3)(s_short, s_reset, s_tolerance)
        return _messages(lambda pos, *b: lib.ism_manchester(c.pulse, c.gap, num, pos, w, *b), device)
    bits = BitBuffer()

    # first rising edge is always counted as a zero
    bits.add_bit(0)

    for n in range(num):
        p, g = pulse[n], gap[n]
        # the pulse or gap is too long or too short, thus invalid
        if s_tolerance > 0 and (p < s_short - s_tolerance or p > s_short * 2 + s_tolerance
                                or g < s_short - s_tolerance or g > s_short * 2 + s_tolerance):
            if p > s_short * 1.5 and p <= s_short * 2 + s_tolerance:
                # long last pulse means with the gap this is a [1]10 transition, add a one
                bits.add_bit(1)
            bits.add_row()
            bits.add_bit(0)  # prepare for new message with hardcoded 0
            time_since_last = 0
        # falling edge is on end of pulse
        elif p + time_since_last > s_short * 1.5:
            # last bit was recorded more than short_width*1.5 samples ago so this pulse start must be a data edge
            bits.add_bit(1)
            time_since_last = 0
        else:
            time_since_last += p

        # end of message?
        if (n == num - 1 or g > s_reset) and bits.num_rows > 0:
            events += _account(device, bits)
            bits.add_bit(0)  # prepare for new message with hardcoded 0
            time_since_last = 0
        # rising edge is on end of gap
        elif g + time_since_last > s_short * 1.5:
            bits.add_bit(0)
            time_since_last = 0
        else:
            time_since_last += g
    return events


def _symbol(pulses, n: int) -> int:
    return pulses.pulse[n // 2] if n % 2 == 0 else pulses.gap[n // 2]


def pulse_slicer_dmc(pulses, device) -> int:
    """Differential Manchester: two short symbols = 1, one long symbol = 0."""
    t = _timing(device, pulses)
    if t is None:
        return 0
    s_short, s_long, s_reset, s_gap, s_sync, s_tolerance = t
    num = len(pulses.pulse)
    bits = BitBuffer()
    events = 0
    n = 0
    while n < num * 2:
        symbol = _symbol(pulses, n)
        if abs(symbol - s_short) < s_tolerance:
            bits.add_bit(1)  # short
            if n + 1 < num * 2:
                n += 1
                symbol = _symbol(pulses, n)
            else:
                symbol = 0
            if abs(symbol - s_short) > s_tolerance:
                if symbol >= s_reset - s_tolerance:
                    n -= 1  # don't expect another short gap at end of message
                elif bits.num_rows > 0 and bits.bits_per_row[bits.num_rows - 1] > 0:
                    bits.add_row()
        elif abs(symbol - s_long) < s_tolerance:
            bits.add_bit(0)  # long
        elif symbol >= s_reset - s_tolerance and bits.num_rows > 0:
            events += _account(device, bits)  # end of message
        n += 1
    return events


def pulse_slicer_piwm_raw(pulses, device) -> int:
    """PIWM raw: every symbol (pulse or gap) is ``round(width / short)`` bits, pulses 1 / gaps 0."""
    t = _timing(device, pulses)
    if t is None:
        return 0
    s_short, s_long, s_reset, s_gap, s_sync, s_tolerance = t
    spu = _f32(pulses.sample_rate / 1.0e6)
    f_short = _f32(1.0 / _f32(device.short_width * spu)) if device.short_width > 0.0 else 0.0
    num = len(pulses.pulse)
    bits = BitBuffer()
    events = 0
    for n in range(num * 2):
        symbol = _symbol(pulses, n)
        w = int(_f32(symbol * f_short) + 0.5)
        if symbol > s_long:
            bits.add_row()
        elif abs(symbol - w * s_short) < s_tolerance:
            for _ in range(w):
                bits.add_bit(1 - n % 2)
        elif symbol < s_reset and bits.num_rows > 0 and bits.bits_per_row[bits.num_rows - 1] > 0:
            bits.add_row()

        if (n == num * 2 - 1 or symbol > s_reset) and bits.num_rows > 0:
            events += _account(device, bits)
    return events


def pulse_slicer_piwm_dc(pulses, device) -> int:
    """PIWM differential: a short symbol = 1, a long symbol = 0, whether pulse or gap."""
    t = _timing(device, pulses)
    if t is None:
        return 0
    s_short, s_long, s_reset, s_gap, s_sync, s_tolerance = t
    num = len(pulses.pulse)
    bits = BitBuffer()
    events = 0
    for n in range(num * 2):
        symbol = _symbol(pulses, n)
        if abs(symbol - s_short) < s_tolerance:
            bits.add_bit(1)
        elif abs(symbol - s_long) < s_tolerance:
            bits.add_bit(0)
        elif symbol < s_reset and bits.num_rows > 0 and bits.bits_per_row[bits.num_rows - 1] > 0:
            bits.add_row()

        if (n == num * 2 - 1 or symbol > s_reset) and bits.num_rows > 0:
            events += _account(device, bits)
    return events


def pulse_slicer_nrzs(pulses, device) -> int:
    """NRZS: pulses longer than a bit period are runs of ones followed by a zero, short pulses are zeros."""
    t = _timing(device, pulses)
    if t is None:
        return 0
    s_short, s_long, s_reset, s_gap, s_sync, s_tolerance = t
    pulse, gap = pulses.pulse, pulses.gap
    num = len(pulse)
    events = 0
    bits = BitBuffer()
    limit = s_short
    if limit == 0:
        return 0
    for n in range(num):
        if pulse[n] > limit:
            for _ in range(pulse[n] // limit):
                bits.add_bit(1)
            bits.add_bit(0)
        elif pulse[n] < limit:
            bits.add_bit(0)

        if n == num - 1 or gap[n] >= s_reset:
            events += _account(device, bits)
    return events


def pulse_slicer_osv1(pulses, device) -> int:
    """Oregon Scientific v1: 12 preamble pulses, an out-of-time sync pulse, then Manchester data."""
    t = _timing(device, pulses)
    if t is None:
        return 0
    s_short, s_long, s_reset, s_gap, s_sync, s_tolerance = t
    pulse, gap = pulses.pulse, pulses.gap
    num = len(pulse)

    def P(i):
        return pulse[i] if i < num else 0

    def G(i):
        return gap[i] if i < num else 0

    preamble = 0
    events = 0
    manbit = 0
    bits = BitBuffer()
    halfbit_min = s_short // 2
    halfbit_max = s_short * 3 // 2
    sync_min = 2 * halfbit_max

    # preamble
    n = 0
    while n < num:
        if pulse[n] > halfbit_min and gap[n] > halfbit_min:
            preamble += 1
            if gap[n] > halfbit_max:
                break
        else:
            return events
        n += 1
    if preamble != 12:
        return events

    # sync
    n += 1
    if P(n) < sync_min or G(n) < sync_min:
        return events

    # data bits - manchester encoding
    # sync gap could be part of data when the first bit is 0
    if G(n) > P(n):
        manbit ^= 1
        if manbit:
            bits.add_bit(0)

    # remaining data bits
    n += 1
    while n < num:
        manbit ^= 1
        if manbit:
            bits.add_bit(1)
        if pulse[n] > halfbit_max:
            manbit ^= 1
            if manbit:
                bits.add_bit(1)
        if (n == num - 1 or gap[n] > s_reset) and bits.num_rows > 0:
            events += _account(device, bits)  # end of message
            return events
        manbit ^= 1
        if manbit:
            bits.add_bit(0)
        if gap[n] > halfbit_max:
            manbit ^= 1
            if manbit:
                bits.add_bit(0)
        n += 1
    return events


def pulse_slicer_rzi(pulses, device) -> int:
    """Return-to-zero inverted: the high run since the last dip counts 1 bits, every gap is a 0 bit."""
    spu = _f32(pulses.sample_rate / 1.0e6)
    s_short = int(_f32(_f32(device.short_width) * spu))
    s_long = int(_f32(_f32(device.long_width) * spu))
    s_reset = int(_f32(_f32(device.reset_limit) * spu))
    s_base = s_long - s_short  # tail-high of a 0-bit's own period
    if ((device.short_width > 0 and s_short <= 0) or (device.long_width > 0 and s_long <= 0)
            or (device.reset_limit > 0 and s_reset <= 0)) or s_long == 0:
        return 0
    pulse, gap = pulses.pulse, pulses.gap
    num = len(pulse)
    bits = BitBuffer()
    events = 0
    at_start = True  # true for the first pulse, and the first pulse after a reset
    for n in range(num):
        high = pulse[n]
        # C integer division truncates toward zero
        v = (high + s_long // 2) if at_start else (high - s_base + s_long // 2)
        ones = int(v / s_long) if v < 0 else v // s_long
        at_start = False
        if ones < 0:
            ones = 0
        for _ in range(ones):
            bits.add_bit(1)

        if gap[n] > s_reset or n == num - 1:
            # end of message
            if bits.bits_per_row[0] > 0:
                events += _account(device, bits)
            bits = BitBuffer()
            at_start = True
            continue
        # any gap short of the reset limit is this coding's only kind of gap: the dip marking a 0-bit
        bits.add_bit(0)
    return events


def pulse_slicer_string(code: str, device) -> int:
    """Run a decoder on a bit string (``pulse_slicer_string``): ``code`` is a ``bitbuffer_parse`` string."""
    bits = BitBuffer.from_code(code)
    return _account(device, bits)


#: modulation -> slicer, as in ``run_ook_demods`` / ``run_fsk_demods`` of r_api.c
SLICERS = {
    OOK_PULSE_PCM: pulse_slicer_pcm,
    OOK_PULSE_PPM: pulse_slicer_ppm,
    OOK_PULSE_PWM: pulse_slicer_pwm,
    OOK_PULSE_MANCHESTER_ZEROBIT: pulse_slicer_manchester_zerobit,
    OOK_PULSE_PIWM_RAW: pulse_slicer_piwm_raw,
    OOK_PULSE_PIWM_DC: pulse_slicer_piwm_dc,
    OOK_PULSE_DMC: pulse_slicer_dmc,
    OOK_PULSE_PWM_OSV1: pulse_slicer_osv1,
    OOK_PULSE_NRZS: pulse_slicer_nrzs,
    OOK_PULSE_RZI: pulse_slicer_rzi,
    FSK_PULSE_PCM: pulse_slicer_pcm,
    FSK_PULSE_PWM: pulse_slicer_pwm,
    FSK_PULSE_MANCHESTER_ZEROBIT: pulse_slicer_manchester_zerobit,
}
OOK_MODULATIONS = frozenset(m for m in SLICERS if m < 16)
FSK_MODULATIONS = frozenset(m for m in SLICERS if 16 <= m < 32)


def slice(pulses, device) -> int:
    """Run the slicer matching ``device.modulation``; returns the number of decoded messages."""
    fn = SLICERS.get(device.modulation)
    return fn(pulses, device) if fn else 0
