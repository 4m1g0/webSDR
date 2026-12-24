"""Pulse detection: the OOK envelope state machine and the FSK pulse detectors, ported from rtl_433
src/pulse_detect.c, src/pulse_detect_fsk.c and the package loop of src/r_flow.c (``detect_package``).

Ported from rtl_433 (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark, (C) 2019 Benjamin Larsson,
(C) 2020 and (C) 2022 Christian W. Zuckschwerdt.

Pipeline (same as rtl_433)::

    envelope (AM, low passed) ---> PulseDetector.package()  ---> OOK pulse train   -> OOK slicers
    FM discriminator ------------> FskDetector x4 on the carrier span (first envelope pulse) -> FSK pulse trains -> FSK slicers

``Demodulator.run`` is the whole-buffer driver (it processes the entire input as one buffer, which is what rtl_433 does
for capture files; for live streams feed it blocks that end in silence, or use ``PulseDetector`` directly).

Speed: the sample loops are plain Python on lists. In the idle state (no carrier) blocks of 256 samples that provably
contain no pulse start are skipped with numpy and the low-level (noise) estimator is advanced approximately
(``fast=True``; ``fast=False`` is the exact per-sample port).
"""
from __future__ import annotations

import ctypes
import math
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

from websdr import native

from .constants import PD_MAX_GAP_MS, PD_MAX_GAP_RATIO, PD_MAX_PULSES, PD_MIN_GAP_MS, PD_MIN_PULSE_SAMPLES, PD_MIN_PULSES
from .pulse_data import PulseData

__all__ = ["PulseDetector", "FskDetector", "Demodulator", "calc_rssi_snr", "FSK_CLASSIC", "FSK_MINMAX",
           "FSK_HYSTERESIS", "FSK_MEDIAN", "FSK_ORDER_AUTO", "PULSE_DETECT_END", "PULSE_DETECT_OOK",
           "PULSE_DETECT_START", "PULSE_DETECT_PULSE", "PULSE_DETECT_RESTART", "PULSE_DETECT_RETRY"]

# envelope detector events
PULSE_DETECT_END = 0
PULSE_DETECT_OOK = 1
PULSE_DETECT_START = 2
PULSE_DETECT_PULSE = 3
PULSE_DETECT_RESTART = 4
PULSE_DETECT_RETRY = 5

# OOK adaptive level estimator constants
OOK_MAX_HIGH_LEVEL = 16383   # DB_TO_AMP(0): maximum estimate for high level (-0 dB)
OOK_EST_HIGH_RATIO = 64      # slowness of the OOK high level estimator
OOK_EST_LOW_RATIO = 1024     # slowness of the OOK low level (noise) estimator (very slow)
PD_FSK_MAX_LEADIN_US = 200
PD_FSK_MIN_LEADIN_GAP_US = 200

STATE_IDLE, STATE_PULSE, STATE_GAP_START, STATE_GAP = 0, 1, 2, 3

# FSK
FSK_DEFAULT_FM_DELTA = 6000
FSK_EST_SLOW = 64
FSK_EST_FAST = 16
FSK_MINMAX_DECAY = 10
FSK_MINMAX_HYSTERESIS_DIVISOR = 3
FSK_MIN_RESTART_BURST_US = 7500
FSK_CLASSIC, FSK_MINMAX, FSK_HYSTERESIS, FSK_MEDIAN = 0, 1, 2, 3
FSK_ORDER_AUTO = (FSK_CLASSIC, FSK_MINMAX, FSK_HYSTERESIS, FSK_MEDIAN)
_FSK_INIT, _FSK_FH, _FSK_FL, _FSK_ERROR = 0, 1, 2, 3


class _Package(ctypes.Structure):
    """``struct pkg`` of websdr/native/ism.c."""

    _fields_ = [(f, ctypes.c_int64) for f in (
        "state pulse_length max_pulse dc low high lead_in eop fsk_num fsk_retry pending_gap num offset start_ago end_ago ook_low ook_high f1 "
        "span0 span1 cleared").split()] + [("pulse", ctypes.c_int64 * 4), ("gap", ctypes.c_int64 * 4)]


class _Fsk(ctypes.Structure):
    """``struct fsk`` of websdr/native/ism.c."""

    _fields_ = [("plen", ctypes.c_int64), ("state", ctypes.c_int64), ("f1", ctypes.c_int64), ("f2", ctypes.c_int64),
                ("vmax", ctypes.c_int64), ("vmin", ctypes.c_int64), ("skip", ctypes.c_int64), ("median", ctypes.c_int64 * 3),
                ("median_count", ctypes.c_int64), ("num", ctypes.c_int64), ("offset", ctypes.c_int64), ("np", ctypes.c_int64),
                ("ng", ctypes.c_int64), ("pulse", ctypes.c_int64 * (PD_MAX_PULSES + 2)), ("gap", ctypes.c_int64 * (PD_MAX_PULSES + 2))]


def _td(a: int, b: int) -> int:
    """C integer division (truncates toward zero)."""
    return -((-a) // b) if a < 0 else a // b


class _Work:
    """Mutable pulse accumulator with an explicit pulse counter (the C ``pulse_data_t`` arrays)."""

    __slots__ = ("pulse", "gap", "num", "sample_rate", "offset", "start_ago", "end_ago", "ook_low_estimate",
                 "ook_high_estimate", "fsk_f1_est", "fsk_f2_est")

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self.pulse: list[int] = []
        self.gap: list[int] = []
        self.num = 0
        self.sample_rate = 0
        self.offset = 0
        self.start_ago = 0
        self.end_ago = 0
        self.ook_low_estimate = 0
        self.ook_high_estimate = 0
        self.fsk_f1_est = 0
        self.fsk_f2_est = 0

    def set_pulse(self, i: int, v: int) -> None:
        p = self.pulse
        if i < len(p):
            p[i] = v
        else:
            while len(p) < i:
                p.append(0)
            p.append(v)

    def set_gap(self, i: int, v: int) -> None:
        g = self.gap
        if i < len(g):
            g[i] = v
        else:
            while len(g) < i:
                g.append(0)
            g.append(v)

    def shift(self) -> None:
        offs = PD_MAX_PULSES // 2
        del self.pulse[:offs]
        del self.gap[:offs]
        self.num -= offs
        self.offset += offs

    def to_pulse_data(self) -> PulseData:
        n = self.num
        pulse = self.pulse[:n]
        gap = self.gap[:n]
        while len(pulse) < n:
            pulse.append(0)
        while len(gap) < n:
            gap.append(0)
        return PulseData(pulse=pulse, gap=gap, sample_rate=self.sample_rate, offset=self.offset, depth_bits=8,
                         start_ago=self.start_ago, end_ago=self.end_ago, ook_low_estimate=self.ook_low_estimate,
                         ook_high_estimate=self.ook_high_estimate, fsk_f1_est=self.fsk_f1_est,
                         fsk_f2_est=self.fsk_f2_est)


# =====================================================================================================================
# OOK envelope detector
# =====================================================================================================================
class PulseDetector:
    """The OOK envelope pulse detector (``pulse_detect_t`` / ``pulse_detect_package``)."""

    def __init__(self, use_mag_est: bool = False, fixed_high_level_db: float = 0.0, min_high_level_db: float = -12.1442,
                 high_low_ratio_db: float = 9.0, fast: bool = True) -> None:
        self.fast = fast
        self.am_np: Optional[np.ndarray] = None
        self.set_levels(use_mag_est, fixed_high_level_db, min_high_level_db, high_low_ratio_db)
        self.reset()

    def set_levels(self, use_mag_est: bool, fixed_high_level: float, min_high_level: float, high_low_ratio: float) -> None:
        """``pulse_detect_set_levels`` (levels in dB full scale; ``fixed_high_level`` < 0 overrides the auto level)."""
        f32 = np.float32
        self.use_mag_est = use_mag_est
        if use_mag_est:
            self.ook_fixed_high_level = int(10 ** float((f32(fixed_high_level) + f32(84.2884)) / f32(20))) if fixed_high_level < 0 else 0
            self.ook_min_high_level = int(10 ** float((f32(min_high_level) + f32(84.2884)) / f32(20)))
            self.ook_high_low_ratio = int(0.5 + 10 ** (high_low_ratio / 20.0))
        else:
            self.ook_fixed_high_level = int(10 ** float((f32(fixed_high_level) + f32(42.1442)) / f32(10))) if fixed_high_level < 0 else 0
            self.ook_min_high_level = int(10 ** float((f32(min_high_level) + f32(42.1442)) / f32(10)))
            self.ook_high_low_ratio = int(0.5 + 10 ** (high_low_ratio / 10.0))

    def reset(self) -> None:
        """``pulse_detect_reset``."""
        self.ook_state = STATE_IDLE
        self.pulse_length = 0
        self.max_pulse = 0
        self.data_counter = 0
        self.buffer_started = 0
        self.lead_in_counter = 0
        self.ook_low_estimate = 0
        self.ook_high_estimate = 0
        self.pending_gap = 0
        self.fsk_pulse_num = 0
        self.fsk_retry = 0
        self.eop_on_spurious = 0

    def retry_fsk(self) -> None:
        """``pulse_detect_retry_fsk``: reject a carrier package, keep the envelope, try FSK again on the next pulse."""
        if not self.fsk_retry:
            self.fsk_retry = 1

    def skip_package(self) -> None:
        """``pulse_detect_skip_package``: accept a carrier package at PULSE and discard its OOK envelope."""
        self.ook_state = STATE_IDLE
        self.pending_gap = 0
        self.eop_on_spurious = 0
        self.fsk_retry = 0

    # ------------------------------------------------------------------------------------------------------------
    def package(self, am: list, fm: list, length: int, samp_rate: int, sample_offset: int, pulses: _Work,
                span: list) -> int:
        """``pulse_detect_package``: consume samples until an event. ``am`` / ``fm`` are lists of ints, ``span`` is
        a ``[start, len]`` list filled with the newly consumed carrier samples. Returns a ``PULSE_DETECT_*`` event."""
        s = self
        span[0] = s.data_counter
        span[1] = 0

        if length > 0 and not s.buffer_started:
            pulses.start_ago += length
            s.buffer_started = 1

        # if the caller kept the OOK package, consume the confirmed gap sample
        if s.pending_gap:
            if pulses.num == s.fsk_pulse_num:
                span[1] = 1
            s.data_counter += 1
            s.pending_gap = 0

        # special case: flush any partial package
        if length == 0:
            st = s.ook_state
            if st == STATE_PULSE:
                if s.pulse_length < PD_MIN_PULSE_SAMPLES:
                    if pulses.num <= 1:
                        s.ook_state = STATE_IDLE
                        st = None
                    else:
                        s.ook_state = STATE_GAP
                        st = STATE_GAP_START  # fall through
                else:
                    pulses.set_pulse(pulses.num, s.pulse_length)
                    s.max_pulse = max(s.pulse_length, s.max_pulse)
                    s.pulse_length = 0
                    s.ook_state = STATE_GAP_START
                    st = STATE_GAP_START
            if st == STATE_GAP_START:
                s.ook_state = STATE_GAP
                pulses.ook_low_estimate = s.ook_low_estimate
                pulses.ook_high_estimate = s.ook_high_estimate
                pulses.end_ago = 0
                return PULSE_DETECT_PULSE
            if st == STATE_GAP:
                pulses.set_gap(pulses.num, s.pulse_length)
                pulses.num += 1
                s.ook_state = STATE_IDLE
                pulses.ook_low_estimate = s.ook_low_estimate
                pulses.ook_high_estimate = s.ook_high_estimate
                pulses.end_ago = length - s.data_counter
                return PULSE_DETECT_OOK

        samples_per_ms = samp_rate // 1000
        min_high = s.ook_min_high_level
        ratio = s.ook_high_low_ratio
        fixed = s.ook_fixed_high_level
        max_gap_samples = PD_MAX_GAP_MS * samples_per_ms
        min_gap_samples = PD_MIN_GAP_MS * samples_per_ms
        lib = native.get("ism") if isinstance(am, np.ndarray) else None
        if lib:
            return s._package(lib, am, fm, length, samp_rate, sample_offset, pulses, span)
        fast = s.fast and s.am_np is not None
        am_np = s.am_np

        # local copies of the state
        state = s.ook_state
        pulse_length = s.pulse_length
        max_pulse = s.max_pulse
        dc = s.data_counter
        low = s.ook_low_estimate
        high = max(s.ook_high_estimate, min_high)
        lead_in = s.lead_in_counter
        eop_on_spurious = s.eop_on_spurious
        fsk_pulse_num = s.fsk_pulse_num
        fsk_retry = s.fsk_retry
        BLOCK = 256

        try:
            while dc < length:
                if state == STATE_IDLE and fast and dc + 16 < length:
                    # fast path: skip a block that cannot contain a pulse start
                    end = min(dc + BLOCK, length)
                    seg = am_np[dc:end]
                    mx = int(seg.max())
                    step_max = low // OOK_EST_LOW_RATIO + 2
                    low_min = max(0, low - (end - dc) * step_max)
                    thr_min = (low_min + min(max(ratio * low_min, min_high), OOK_MAX_HIGH_LEVEL)) // 2
                    if fixed:
                        thr_min = fixed
                    if mx <= thr_min + thr_min // 8:
                        tgt = int(np.median(seg))
                        n = end - dc
                        low += max(-n, min(n, tgt - low))
                        if low < 0:
                            low = 0
                        high = max(ratio * low, min_high)
                        lead_in = min(lead_in + n, OOK_EST_LOW_RATIO + 1)
                        dc = end
                        continue

                am_n = am[dc]
                thr = (low + min(high, OOK_MAX_HIGH_LEVEL)) // 2
                if fixed != 0:
                    thr = fixed
                hyst = thr // 8

                if state == STATE_IDLE:
                    if am_n > thr + hyst and lead_in > OOK_EST_LOW_RATIO:
                        # initialize all data
                        pulses.clear()
                        pulses.sample_rate = samp_rate
                        pulses.offset = sample_offset + dc
                        pulses.start_ago = length - dc
                        pulse_length = 0
                        max_pulse = 0
                        eop_on_spurious = 0
                        fsk_pulse_num = 0
                        fsk_retry = 0
                        state = STATE_PULSE
                        dc += 1
                        span[1] = 0
                        return PULSE_DETECT_START
                    else:
                        # estimate low (noise) level
                        delta = am_n - low
                        low += _td(delta, OOK_EST_LOW_RATIO)
                        low += 1 if delta > 0 else -1
                        high = ratio * low
                        high = max(high, min_high)
                        if lead_in <= OOK_EST_LOW_RATIO:
                            lead_in += 1
                elif state == STATE_PULSE:
                    pulse_length += 1
                    # end of pulse detected?
                    if am_n < thr - hyst:
                        # check for spurious short pulses
                        if pulse_length < PD_MIN_PULSE_SAMPLES:
                            if pulses.num <= 1:
                                state = STATE_IDLE  # if this was the first pulse go back to idle
                            else:
                                eop_on_spurious = 1  # otherwise emit a package, which then goes back to idle
                                state = STATE_GAP
                        else:
                            pulses.set_pulse(pulses.num, pulse_length)
                            max_pulse = max(pulse_length, max_pulse)
                            pulse_length = 0
                            state = STATE_GAP_START
                    else:
                        # still pulse: calculate OOK high level estimate
                        high += _td(am_n, OOK_EST_HIGH_RATIO) - _td(high, OOK_EST_HIGH_RATIO)
                        high = max(high, min_high)
                        # estimate pulse carrier frequency
                        pulses.fsk_f1_est += _td(fm[dc], OOK_EST_HIGH_RATIO) - _td(pulses.fsk_f1_est, OOK_EST_HIGH_RATIO)
                    if pulses.num == fsk_pulse_num:
                        if not span[1]:
                            span[0] = dc
                        span[1] += 1
                elif state == STATE_GAP_START:
                    pulse_length += 1
                    # pulse detected again already? (this is a spurious short gap)
                    if am_n > thr + hyst:
                        pulse_length += pulses.pulse[pulses.num]  # restore counter
                        state = STATE_PULSE
                    # or this gap is for real?
                    elif pulse_length >= PD_MIN_PULSE_SAMPLES:
                        state = STATE_GAP
                        pulses.ook_low_estimate = low
                        pulses.ook_high_estimate = high
                        pulses.end_ago = length - dc
                        s.pending_gap = 1
                        return PULSE_DETECT_PULSE
                    if pulses.num == fsk_pulse_num:
                        if not span[1]:
                            span[0] = dc
                        span[1] += 1
                elif state == STATE_GAP:
                    pulse_length += 1
                    # new pulse detected?
                    if am_n > thr + hyst:
                        pulses.set_gap(pulses.num, pulse_length)  # store gap width
                        pulses.num += 1  # next pulse

                        # EOP if too many pulses
                        if pulses.num >= PD_MAX_PULSES:
                            state = STATE_IDLE
                            eop_on_spurious = 0
                            fsk_retry = 0
                            pulses.ook_low_estimate = low
                            pulses.ook_high_estimate = high
                            pulses.end_ago = length - dc
                            return PULSE_DETECT_OOK

                        pulse_length = 0
                        state = STATE_PULSE

                        # a short first pulse followed by a clear gap is likely a transmitter key-up transient:
                        # restart FSK detection on this second pulse. OOK pulse data is unaffected.
                        if (pulses.num == 1 and pulses.pulse[0] < PD_FSK_MAX_LEADIN_US * samples_per_ms // 1000
                                and pulses.gap[0] >= PD_FSK_MIN_LEADIN_GAP_US * samples_per_ms // 1000):
                            fsk_pulse_num = 1
                            dc += 1
                            span[1] = 0
                            return PULSE_DETECT_RESTART
                        # after a rejected carrier package try FSK detection on the next pulse
                        if fsk_retry == 1:
                            fsk_retry = 2
                            fsk_pulse_num = pulses.num
                            dc += 1
                            span[1] = 0
                            return PULSE_DETECT_RETRY

                    # EOP if gap is too long
                    if (eop_on_spurious
                            or (pulse_length > PD_MAX_GAP_RATIO * max_pulse and pulse_length > min_gap_samples)
                            or pulse_length > max_gap_samples):
                        pulses.set_gap(pulses.num, pulse_length)
                        pulses.num += 1
                        state = STATE_IDLE
                        eop_on_spurious = 0
                        fsk_retry = 0
                        pulses.ook_low_estimate = low
                        pulses.ook_high_estimate = high
                        pulses.end_ago = length - dc
                        return PULSE_DETECT_OOK
                dc += 1

            dc = 0
            s.buffer_started = 0
            return PULSE_DETECT_END
        finally:
            s.ook_state = state
            s.pulse_length = pulse_length
            s.max_pulse = max_pulse
            s.data_counter = dc
            s.ook_low_estimate = low
            s.ook_high_estimate = high
            s.lead_in_counter = lead_in
            s.eop_on_spurious = eop_on_spurious
            s.fsk_pulse_num = fsk_pulse_num
            s.fsk_retry = fsk_retry

    def _package(self, lib, am: np.ndarray, fm: np.ndarray, length: int, samp_rate: int, sample_offset: int, pulses: _Work, span: list) -> int:
        """The loop of ``package`` in C."""
        s, base = self, pulses.num
        old = [a[base] if base < len(a) else -1 for a in (pulses.pulse, pulses.gap)]
        cfg = (ctypes.c_int64 * 6)(s.ook_min_high_level, s.ook_high_low_ratio, s.ook_fixed_high_level, samp_rate // 1000,
                                   s.fast and s.am_np is not None, sample_offset)
        c = _Package(s.ook_state, s.pulse_length, s.max_pulse, s.data_counter, s.ook_low_estimate, s.ook_high_estimate, s.lead_in_counter,
                     s.eop_on_spurious, s.fsk_pulse_num, s.fsk_retry, s.pending_gap, base, pulses.offset, pulses.start_ago, pulses.end_ago,
                     pulses.ook_low_estimate, pulses.ook_high_estimate, pulses.fsk_f1_est, span[0], span[1], 0, (old[0], -1, -1, -1), (old[1], -1, -1, -1))
        event = lib.ism_package(am.ctypes.data, fm.ctypes.data, length, cfg, ctypes.byref(c))
        s.ook_state, s.pulse_length, s.max_pulse, s.data_counter = c.state, c.pulse_length, c.max_pulse, c.dc
        s.ook_low_estimate, s.ook_high_estimate, s.lead_in_counter, s.eop_on_spurious = c.low, c.high, c.lead_in, c.eop
        s.fsk_pulse_num, s.fsk_retry, s.pending_gap = c.fsk_num, c.fsk_retry, c.pending_gap
        span[0], span[1] = c.span0, c.span1
        if event == PULSE_DETECT_END:
            s.buffer_started = 0
        if c.cleared:
            pulses.clear()
            pulses.sample_rate = samp_rate
        else:
            for i in range(4):
                if c.pulse[i] >= 0:
                    pulses.set_pulse(base + i, c.pulse[i])
                if c.gap[i] >= 0:
                    pulses.set_gap(base + i, c.gap[i])
        pulses.num, pulses.offset, pulses.start_ago, pulses.end_ago = c.num, c.offset, c.start_ago, c.end_ago
        pulses.ook_low_estimate, pulses.ook_high_estimate, pulses.fsk_f1_est = c.ook_low, c.ook_high, c.f1
        return event


# =====================================================================================================================
# FSK pulse detectors
# =====================================================================================================================
class FskDetector:
    """State of one FSK pulse detector (``pulse_detect_fsk_t``) plus its output pulse train."""

    def __init__(self, detector: int) -> None:
        self.detector = detector
        self.out = _Work()
        self.init()

    def init(self) -> None:
        self.fsk_pulse_length = 0
        self.fsk_state = _FSK_INIT
        self.fm_f1_est = 0
        self.fm_f2_est = 0
        self.var_test_max = -32768
        self.var_test_min = 32767
        self.skip_samples = 40
        self.restarted = 0
        self.first_pulse = 0
        self.median_samples = [0, 0, 0]
        self.median_count = 0

    # ---------------------------------------------------------------------------------------------------- classic
    def _classic(self, fm: list, start: int, n: int) -> None:
        o = self.out
        f1 = self.fm_f1_est
        f2 = self.fm_f2_est
        plen = self.fsk_pulse_length
        state = self.fsk_state
        for i in range(start, start + n):
            fm_n = fm[i]
            d1 = abs(fm_n - f1)
            d2 = abs(fm_n - f2)
            plen += 1
            if state == _FSK_INIT:
                if plen < PD_MIN_PULSE_SAMPLES:
                    f1 = _td(f1, 2) + _td(fm_n, 2)  # quick initial estimator
                elif d1 > FSK_DEFAULT_FM_DELTA // 2:
                    if fm_n > f1:
                        # positive frequency delta - initial frequency was low (gap)
                        state = _FSK_FH
                        f2 = f1
                        f1 = fm_n
                        o.set_pulse(0, 0)
                        o.set_gap(0, plen)
                        o.num += 1
                        plen = 0
                    else:
                        # negative frequency delta - initial frequency was high (pulse)
                        state = _FSK_FL
                        f2 = fm_n
                        o.set_pulse(0, plen)
                        plen = 0
                else:
                    f1 += _td(fm_n, FSK_EST_FAST) - _td(f1, FSK_EST_FAST)
            elif state == _FSK_FH:  # pulse high at F1 frequency
                if d1 > d2:
                    state = _FSK_FL
                    if plen >= PD_MIN_PULSE_SAMPLES:
                        o.set_pulse(o.num, plen)
                        plen = 0
                    else:
                        # rewind to last gap
                        plen += o.gap[o.num - 1]
                        o.num -= 1
                        if o.num == 0 and o.pulse[0] == 0:
                            f1 = f2  # switch back estimates
                            state = _FSK_INIT
                else:
                    if fm_n > f1:
                        f1 += _td(fm_n, FSK_EST_FAST) - _td(f1, FSK_EST_FAST)
                    else:
                        f1 += _td(fm_n, FSK_EST_SLOW) - _td(f1, FSK_EST_SLOW)
            elif state == _FSK_FL:  # pulse gap at F2 frequency
                if d2 > d1:
                    state = _FSK_FH
                    if plen >= PD_MIN_PULSE_SAMPLES:
                        o.set_gap(o.num, plen)
                        o.num += 1
                        plen = 0
                        if o.num >= PD_MAX_PULSES:
                            o.shift()
                    else:
                        # rewind to last pulse
                        plen += o.pulse[o.num]
                        if o.num == 0:
                            state = _FSK_INIT
                else:
                    if fm_n < f2:
                        f2 += _td(fm_n, FSK_EST_FAST) - _td(f2, FSK_EST_FAST)
                    else:
                        f2 += _td(fm_n, FSK_EST_SLOW) - _td(f2, FSK_EST_SLOW)
        self.fm_f1_est = f1
        self.fm_f2_est = f2
        self.fsk_pulse_length = plen
        self.fsk_state = state

    # ---------------------------------------------------------------------------------------------------- minmax
    def _median3(self, sample: int) -> int:
        ms = self.median_samples
        if self.median_count < 3:
            ms[self.median_count] = sample
            self.median_count += 1
            return sample
        ms[0], ms[1], ms[2] = ms[1], ms[2], sample
        a, b, c = ms
        return a + b + c - min(a, b, c) - max(a, b, c)

    def _minmax(self, fm: list, start: int, n: int, use_hysteresis: bool, decay: int, use_median: bool) -> None:
        o = self.out
        for i in range(start, start + n):
            fm_n = fm[i]
            if use_median:
                fm_n = self._median3(fm_n)
            if not self.skip_samples:
                vmax = max(fm_n, self.var_test_max)
                vmin = min(fm_n, self.var_test_min)
                mid = _td(vmax + vmin, 2)
                if fm_n > mid:
                    vmax -= decay
                if fm_n < mid:
                    vmin += decay
                self.var_test_max = vmax
                self.var_test_min = vmin
                spn = vmax - vmin
                hyst = spn // FSK_MINMAX_HYSTERESIS_DIVISOR if use_hysteresis and spn > 0 else 0

                self.fsk_pulse_length += 1
                st = self.fsk_state
                if st == _FSK_INIT:
                    if fm_n > mid:
                        self.fsk_state = _FSK_FH
                    if fm_n <= mid:
                        self.fsk_state = _FSK_FL
                elif st == _FSK_FH:
                    if fm_n < mid - hyst:
                        self.fsk_state = _FSK_FL
                        o.set_pulse(o.num, self.fsk_pulse_length)
                        self.fsk_pulse_length = 0
                    self.fm_f2_est += _td(fm_n, FSK_EST_SLOW) - _td(self.fm_f2_est, FSK_EST_SLOW)
                elif st == _FSK_FL:
                    if fm_n > mid + hyst:
                        self.fsk_state = _FSK_FH
                        o.set_gap(o.num, self.fsk_pulse_length)
                        o.num += 1
                        self.fsk_pulse_length = 0
                        if o.num >= PD_MAX_PULSES:
                            o.shift()
                    self.fm_f1_est += _td(fm_n, FSK_EST_SLOW) - _td(self.fm_f1_est, FSK_EST_SLOW)
            if self.skip_samples > 0:
                self.skip_samples -= 1

    def feed(self, fm: list, start: int, n: int) -> None:
        """Process ``n`` FM samples from ``fm[start:]`` (state and partial pulses are kept)."""
        d = self.detector
        lib = native.get("ism") if isinstance(fm, np.ndarray) else None
        if lib:
            self._feed(lib, fm[start:start + n])
        elif d == FSK_CLASSIC:
            self._classic(fm, start, n)
        elif d == FSK_MINMAX:
            self._minmax(fm, start, n, False, FSK_MINMAX_DECAY, False)
        elif d == FSK_HYSTERESIS:
            self._minmax(fm, start, n, True, FSK_MINMAX_DECAY, False)
        else:
            self._minmax(fm, start, n, False, 0, True)

    def _feed(self, lib, fm: np.ndarray) -> None:
        """``feed`` in C."""
        o, d = self.out, self.detector
        c = _Fsk(self.fsk_pulse_length, self.fsk_state, self.fm_f1_est, self.fm_f2_est, self.var_test_max, self.var_test_min,
                 self.skip_samples, tuple(self.median_samples), self.median_count, o.num, o.offset, len(o.pulse), len(o.gap))
        c.pulse[:c.np], c.gap[:c.ng] = o.pulse, o.gap
        if d == FSK_CLASSIC:
            lib.ism_fsk_classic(fm.ctypes.data, len(fm), ctypes.byref(c))
        else:
            lib.ism_fsk_minmax(fm.ctypes.data, len(fm), d == FSK_HYSTERESIS, 0 if d == FSK_MEDIAN else FSK_MINMAX_DECAY, d == FSK_MEDIAN, ctypes.byref(c))
        self.fsk_pulse_length, self.fsk_state, self.fm_f1_est, self.fm_f2_est = c.plen, c.state, c.f1, c.f2
        self.var_test_max, self.var_test_min, self.skip_samples = c.vmax, c.vmin, c.skip
        self.median_samples, self.median_count = list(c.median), c.median_count
        o.num, o.offset, o.pulse, o.gap = c.num, c.offset, c.pulse[:c.np], c.gap[:c.ng]

    def package(self, fm: list, span: list, event: int, pulses: _Work, samp_rate: int) -> int:
        """``pulse_detect_fsk_package``: consume one envelope event and its carrier span. Returns 1 if a complete FSK
        package is ready (only possible at ``PULSE_DETECT_PULSE``)."""
        if event in (PULSE_DETECT_START, PULSE_DETECT_RESTART, PULSE_DETECT_RETRY):
            first = 0 if event == PULSE_DETECT_START else pulses.num
            skip = sum(pulses.pulse[i] + pulses.gap[i] for i in range(first))
            self.init()
            self.restarted = 1 if event == PULSE_DETECT_RESTART else 0
            self.first_pulse = first
            o = self.out
            o.clear()
            o.sample_rate = pulses.sample_rate
            o.offset = pulses.offset + skip
            o.start_ago = pulses.start_ago - skip
            return 0
        if span[1]:
            self.feed(fm, span[0], span[1])
        if event != PULSE_DETECT_PULSE or self.out.num <= PD_MIN_PULSES:
            return 0
        # after a lead-in only accept a long burst, a short pulse is OOK data
        if self.restarted:
            fp = pulses.pulse[self.first_pulse] if self.first_pulse < len(pulses.pulse) else 0
            if fp < int(FSK_MIN_RESTART_BURST_US * (samp_rate // 1000) / 1000):
                return 0
        return 1

    def finalize(self, pulses: _Work) -> PulseData:
        """``pulse_detect_fsk_finalize``: store the last pulse/gap and the estimates, return the pulse train."""
        o = self.out
        if self.detector == FSK_CLASSIC:
            self._wrap_up(o)
        else:
            # drop a final F1 run shorter than a proper pulse (noise after the carrier ends)
            if not (self.fsk_state == _FSK_FH and self.fsk_pulse_length + 1 < PD_MIN_PULSE_SAMPLES):
                self._wrap_up(o)
        o.fsk_f1_est = self.fm_f1_est
        o.fsk_f2_est = self.fm_f2_est
        o.ook_low_estimate = pulses.ook_low_estimate
        o.ook_high_estimate = pulses.ook_high_estimate
        o.end_ago = pulses.end_ago
        return o.to_pulse_data()

    def _wrap_up(self, o: _Work) -> None:
        if o.num < PD_MAX_PULSES:
            self.fsk_pulse_length += 1
            if self.fsk_state == _FSK_FH:
                o.set_pulse(o.num, self.fsk_pulse_length)
                o.set_gap(o.num, 0)
            else:
                o.set_gap(o.num, self.fsk_pulse_length)
            o.num += 1


# =====================================================================================================================
# glue
# =====================================================================================================================
def calc_rssi_snr(pd: PulseData, samp_rate: int, center_freq: float, use_mag_est: bool = False,
                  sample_size: int = 2) -> None:
    """``calc_rssi_snr`` of r_flow.c: fill frequency, rssi, snr and noise of a pulse train."""
    high = pd.ook_high_estimate if pd.ook_high_estimate > 0 else 1
    low = pd.ook_low_estimate if pd.ook_low_estimate > 0 else 1
    max_est = min(high, OOK_MAX_HIGH_LEVEL)
    asnr = max_est / low
    foffs1 = pd.fsk_f1_est / 32767.0 * samp_rate / 2.0
    foffs2 = pd.fsk_f2_est / 32767.0 * samp_rate / 2.0
    pd.freq1_hz = foffs1 + center_freq
    pd.freq2_hz = foffs2 + center_freq
    pd.centerfreq_hz = center_freq
    pd.depth_bits = sample_size * 4
    if sample_size == 2 and not use_mag_est:
        pd.range_db = 42.1442
        pd.rssi_db = 10.0 * math.log10(high) - 42.1442
        pd.noise_db = 10.0 * math.log10(low) - 42.1442
        pd.snr_db = 10.0 * math.log10(asnr)
    else:
        pd.range_db = 84.2884
        pd.rssi_db = 20.0 * math.log10(high) - 84.2884
        pd.noise_db = 20.0 * math.log10(low) - 84.2884
        pd.snr_db = 20.0 * math.log10(asnr)


@dataclass
class DemodStats:
    ook_packages: int = 0
    fsk_packages: int = 0
    events: int = 0


class Demodulator:
    """Whole-buffer package driver: the ``detect_package`` / ``push_sdr_flow`` loop of rtl_433's r_flow.c.

    ``handler`` provides ``ook(pulse_data) -> n_events`` and ``fsk(candidates) -> n_events`` where ``candidates`` is a
    list of PulseData (one per FSK detector that has a package ready, in detector order) tried in order until one decodes.
    """

    def __init__(self, fsk_detectors=FSK_ORDER_AUTO, use_mag_est: bool = False, fast: bool = True,
                 min_high_level_db: float = -12.1442, fixed_high_level_db: float = 0.0,
                 high_low_ratio_db: float = 9.0) -> None:
        self.order = tuple(fsk_detectors)
        self.use_mag_est = use_mag_est
        self.pd = PulseDetector(use_mag_est, fixed_high_level_db, min_high_level_db, high_low_ratio_db, fast=fast)
        self.fsk = {d: FskDetector(d) for d in self.order}
        self.work = _Work()
        self.stats = DemodStats()

    def run(self, am, fm, samp_rate: int, center_freq: float, handler, sample_offset: int = 0) -> int:
        """Process a whole buffer (``am``: low passed envelope ints, ``fm``: FM ints, equal length) and call the handler
        for every package. Flushes the partial package at the end. Returns the number of decoded events."""
        am_np = np.asarray(am)
        if native.get("ism"):                                # the C loops read arrays, the Python ones are faster on lists
            am_l = np.ascontiguousarray(am_np, dtype=np.int32)
            fm_l = np.ascontiguousarray(fm, dtype=np.int32) if fm is not None else np.zeros(len(am_l), dtype=np.int32)
        else:
            am_l = am_np.tolist()
            fm_l = np.asarray(fm).tolist() if fm is not None else [0] * len(am_l)
        self.pd.am_np = am_np
        n = len(am_l)
        total = 0
        for length in (n, 0):  # the buffer, then the flush call of the end of input
            total += self._run_buffer(am_l, fm_l, length, samp_rate, center_freq, handler, sample_offset)
        return total

    def _run_buffer(self, am, fm, length, samp_rate, center_freq, handler, sample_offset) -> int:
        pd = self.pd
        work = self.work
        order = self.order
        total = 0
        fsk_rejected = 0
        span = [0, 0]
        while True:
            event = pd.package(am, fm, length, samp_rate, sample_offset, work, span)
            if event in (PULSE_DETECT_START, PULSE_DETECT_RESTART, PULSE_DETECT_RETRY):
                fsk_rejected = 0
            ready = []
            for d in order:
                if self.fsk[d].package(fm, span, event, work, samp_rate):
                    ready.append(d)
            accept = (bool(ready) and not fsk_rejected) if len(order) > 1 else (order[0] in ready if order else False)
            if accept:
                cands = []
                for d in order:
                    if d in ready:
                        pdata = self.fsk[d].finalize(work)
                        calc_rssi_snr(pdata, samp_rate, center_freq, self.use_mag_est)
                        cands.append((d, pdata))
                if len(order) == 1:
                    pd.skip_package()
                ev = 0
                if len(order) > 1:
                    # not decoded and classic does not see FSK either: likely an OOK package the min/max detectors
                    # misread. Keep the OOK package, but try FSK again on its next pulse.
                    ev = handler.fsk([p for _, p in cands])
                    if ev == 0 and FSK_CLASSIC not in ready:
                        fsk_rejected = 1
                        pd.retry_fsk()
                        continue
                    pd.skip_package()
                else:
                    ev = handler.fsk([p for _, p in cands])
                self.stats.fsk_packages += 1
                self.stats.events += ev
                total += ev
                continue
            if event == PULSE_DETECT_OOK:
                pdata = work.to_pulse_data()
                calc_rssi_snr(pdata, samp_rate, center_freq, self.use_mag_est)
                pdata.fsk_f2_est = 0
                ev = handler.ook(pdata)
                self.stats.ook_packages += 1
                self.stats.events += ev
                total += ev
                continue
            if event == PULSE_DETECT_END:
                return total
