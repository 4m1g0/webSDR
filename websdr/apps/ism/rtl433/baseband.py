"""Baseband front end (AM envelope and FM discriminator), vectorised port of rtl_433 src/baseband.c.

Ported from rtl_433 (GPL-2.0-or-later), Copyright (C) 2012 Benjamin Larsson, (C) 2015 Tommy Vestermark.

The integer algorithms of C are reproduced with numpy:

* ``envelope_amp_cu8``  : ``envelope_detect_nolut`` (amplitude estimate x^2 + y^2 of the CU8 samples, full scale 16384)
* ``envelope_mag_cu8``  : ``magnitude_est_cu8`` (122/128, 51/128 magnitude estimator, ``use_mag_est``)
* ``lowpass_am``        : ``baseband_low_pass_filter`` (first order IIR, butter(1, 0.05))
* ``demod_fm_cu8``      : ``baseband_demod_FM`` (integer atan2 of x[n] * conj(x[n-1]) and a first order low pass)

The two IIR filters of C truncate in fixed point after every sample, which cannot be vectorised; they are computed in
floating point with ``scipy.signal.lfilter`` and floored (a constant offset of about -3 LSB for the AM path and -2 LSB for
the FM path is subtracted to compensate the per-sample truncation bias of the integer filter). ``exact=True`` runs the
bit-exact integer loop (slow, for verification).
"""
from __future__ import annotations

import math

import numpy as np
from scipy.signal import lfilter

__all__ = ["cu8_to_iq", "envelope_amp_cu8", "envelope_mag_cu8", "lowpass_am", "demod_fm_cu8", "fm_coefficients",
           "avg_db_amp"]

F_SCALE = 15


def _fix(x: float) -> int:
    return int(x * (1 << F_SCALE))


def cu8_to_iq(raw) -> np.ndarray:
    """Interleaved CU8 bytes -> ``(n, 2)`` uint8 array (I, Q)."""
    a = np.frombuffer(raw, dtype=np.uint8) if not isinstance(raw, np.ndarray) else raw.astype(np.uint8, copy=False)
    n = len(a) // 2
    return a[: 2 * n].reshape(n, 2)


def envelope_amp_cu8(iq: np.ndarray) -> np.ndarray:
    """Amplitude envelope of CU8 samples: ``(127 - i)^2 + (127 - q)^2`` (max 32768, full scale 16384), as uint16."""
    x = 127 - iq[:, 0].astype(np.int32)
    y = 127 - iq[:, 1].astype(np.int32)
    return (x * x + y * y).astype(np.uint16)


def envelope_mag_cu8(iq: np.ndarray) -> np.ndarray:
    """Magnitude estimate ``122 * max + 51 * min`` of ``|i - 128|``, ``|q - 128|`` (max 22144), as uint16."""
    x = np.abs(iq[:, 0].astype(np.int32) - 128)
    y = np.abs(iq[:, 1].astype(np.int32) - 128)
    return (122 * np.maximum(x, y) + 51 * np.minimum(x, y)).astype(np.uint16)


def avg_db_amp(env: np.ndarray) -> float:
    """Average level of an amplitude envelope in dB full scale (``AMP_TO_DB``)."""
    if len(env) == 0:
        return -42.1442
    s = float(env.astype(np.uint64).sum())
    return 10.0 * math.log10(s / len(env)) - 42.1442 if s >= len(env) else -42.1442


# AM low pass: a[1] = FIX(0.85408) >> 1, b[0] = b[1] = FIX(0.07296) >> 1, y = (a1*y1 + b0*(x0 + x1)) >> 14
_AM_A1 = _fix(0.85408) >> 1
_AM_B0 = _fix(0.07296) >> 1


def lowpass_am(env: np.ndarray, exact: bool = False) -> np.ndarray:
    """Low pass filter of the envelope (``baseband_low_pass_filter``), returns int32 (C stores int16)."""
    n = len(env)
    if n == 0:
        return np.zeros(0, dtype=np.int32)
    if exact:
        out = np.empty(n, dtype=np.int32)
        x = env.astype(np.int64).tolist()
        y = 0
        xp = 0
        for i in range(n):
            y = (_AM_A1 * y + _AM_B0 * (x[i] + xp)) >> (F_SCALE - 1)
            out[i] = y
            xp = x[i]
        return out
    a1 = _AM_A1 / float(1 << (F_SCALE - 1))
    b0 = _AM_B0 / float(1 << (F_SCALE - 1))
    xf = env.astype(np.float64)
    y = lfilter([b0, b0], [1.0, -a1], xf)
    return np.floor(y - 3.0).astype(np.int32)


def fm_coefficients(samp_rate: int, low_pass: float = 0.1):
    """``(alp1, blp0)`` of the FM low pass for the cutoff ``low_pass`` (fraction of the sample rate, > 1e4 = Hz, >= 1 =
    us time constant), as ``baseband_demod_FM`` computes them (Q0.15, prescaled by 2)."""
    if low_pass > 1e4:
        low_pass = low_pass / samp_rate
    elif low_pass >= 1.0:
        low_pass = 1e6 / low_pass / samp_rate
    ita = 1.0 / math.tan(math.pi / 2 * low_pass)
    gain = 1.0 / (1.0 + ita) / 2  # prescaled by div 2
    return _fix((ita - 1.0) * gain), _fix(gain)


def _tdiv(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """C integer division (truncating toward zero) on int64 arrays."""
    q = np.abs(a) // np.abs(b)
    return np.where((a < 0) != (b < 0), -q, q)


def _atan2_int16(y: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Vectorised ``atan2_int16``: arc tangent with pi == 32767, error max 0.07 rad (same integer arithmetic as C)."""
    i_pi_4 = 32767 // 4
    i_3_pi_4 = 3 * 32767 // 4
    abs_y = np.abs(y)
    pos = x >= 0
    denom = np.where(pos, abs_y + x, abs_y - x)
    denom = np.where(denom == 0, 1, denom)
    num = np.where(pos, i_pi_4 * (x - abs_y), i_pi_4 * (x + abs_y))
    q = _tdiv(num, denom)
    angle = np.where(pos, i_pi_4 - q, i_3_pi_4 - q)
    angle = np.where(y < 0, -angle, angle)
    angle = np.where((x == 0) & (y == 0), 0, angle)
    return angle


def demod_fm_cu8(iq: np.ndarray, samp_rate: int, low_pass: float = 0.1, exact: bool = False) -> np.ndarray:
    """Instantaneous frequency of CU8 samples with a first order low pass (``baseband_demod_FM``).

    Returns int32 samples scaled so that +-32767 corresponds to +-(sample_rate / 2)."""
    n = len(iq)
    if n == 0:
        return np.zeros(0, dtype=np.int32)
    xr = iq[:, 0].astype(np.int64) - 128
    xi = iq[:, 1].astype(np.int64) - 128
    x1r = np.concatenate(([0], xr[:-1]))
    x1i = np.concatenate(([0], xi[:-1]))
    pr = xr * x1r + xi * x1i
    pi = xi * x1r - xr * x1i
    xf = _atan2_int16(pi, pr)
    alp1, blp0 = fm_coefficients(samp_rate, low_pass)
    if exact:
        out = np.empty(n, dtype=np.int32)
        x = xf.tolist()
        y = 0
        xp = 0
        for i in range(n):
            y = (alp1 * y + blp0 * (x[i] + xp)) >> (F_SCALE - 1)
            y = ((y + 32768) & 0xFFFF) - 32768  # int16_t storage
            out[i] = y
            xp = x[i]
        return out
    a1 = alp1 / float(1 << (F_SCALE - 1))
    b0 = blp0 / float(1 << (F_SCALE - 1))
    y = lfilter([b0, b0], [1.0, -a1], xf.astype(np.float64))
    return np.floor(y - 2.0).astype(np.int32)
