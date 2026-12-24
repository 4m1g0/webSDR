"""Streaming IQ -> soft QPSK/OQPSK symbols front end (vectorised numpy, no per-sample Python loops).

Chain: rational resampler to 4 samples/symbol -> AGC -> RRC matched filter -> carrier recovery -> timing recovery.

* Carrier: acquisition by the 4th-power FFT line (works for QPSK and OQPSK, +-``max_cfo`` Hz), then a block-rate
  second-order PLL whose phase detector is the angle of the block sum of y**4 (Viterbi & Viterbi).  The loop runs once
  per 1024-sample block (256 symbols) and derotates the whole block with a vectorised phase ramp.
* Timing: an Oerder-Meyr / squaring estimator per block (|y|^2 for QPSK, Re^2-Im^2 for OQPSK, whose I and Q timing
  tones are in antiphase) drives a second-order PLL on the symbol position and period; symbols are interpolated with a
  cubic Lagrange (Farrow) filter at the 4 sps rate.  For OQPSK the quadrature rail is sampled half a symbol later.
* Output: float32 soft values of the I and Q rail of each symbol (positive/negative arbitrary absolute polarity and
  4-fold phase ambiguity; the frame synchroniser resolves them).
"""
from __future__ import annotations

from math import gcd
from typing import Dict, List, Optional

import numpy as np
from scipy import signal

from websdr import native
from websdr.dsp import NativeFir

SPS = 4
BLOCK = 1024  # samples (256 symbols)


def rrc_taps(beta: float = 0.5, sps: int = SPS, span: int = 10) -> np.ndarray:
    n = span * sps
    t = (np.arange(n + 1) - n / 2) / sps
    h = np.empty_like(t)
    for i, x in enumerate(t):
        if abs(x) < 1e-9:
            h[i] = 1.0 - beta + 4 * beta / np.pi
        elif abs(abs(x) - 1 / (4 * beta)) < 1e-9:
            h[i] = (beta / np.sqrt(2)) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * beta))
                                          + (1 - 2 / np.pi) * np.cos(np.pi / (4 * beta)))
        else:
            h[i] = (np.sin(np.pi * x * (1 - beta)) + 4 * beta * x * np.cos(np.pi * x * (1 + beta))) / \
                   (np.pi * x * (1 - (4 * beta * x) ** 2))
    return (h / np.sqrt(np.sum(h ** 2))).astype(np.float64)


class StreamResampler:
    """Exact rational streaming resampler (polyphase, overlap discard) from fs_in to fs_out."""

    def __init__(self, fs_in: float, fs_out: float):
        fi, fo = int(round(fs_in)), int(round(fs_out))
        g = gcd(fi, fo)
        self.up, self.down = fo // g, fi // g
        self.identity = self.up == self.down
        # context in input samples, a multiple of `down` so that polyphase phase stays aligned
        half = 10 * max(self.up, self.down)  # resample_poly default filter half length (upsampled samples)
        ctx_in = int(np.ceil(half / self.up)) + 4
        self.ctx = -(-ctx_in // self.down) * self.down if self.down > 1 else ctx_in
        self.step = max(self.down, (8192 // self.down) * self.down)
        self._buf = np.zeros(0, dtype=np.complex64)
        self._first = True
        self._half, big = half, max(self.up, self.down)
        self._fir = None if self.identity else NativeFir(signal.firwin(2 * half + 1, 1.0 / big, window=("kaiser", 5.0)) * self.up, self.up)   # resample_poly's

    def feed(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, dtype=np.complex64)
        if self.identity:
            return x
        self._buf = np.concatenate([self._buf, x])
        outs = []
        ctx = self.ctx
        while True:
            lead = 0 if self._first else ctx
            need = lead + self.step + ctx
            if len(self._buf) < need:
                break
            seg = self._buf[:need]
            a = (lead * self.up) // self.down
            b = (self.step * self.up) // self.down
            lib = native.get("dsp")
            if lib:
                outs.append(self._fir.run(lib, seg, a * self.down + self._half, self.down, b))
            else:
                outs.append(signal.resample_poly(seg, self.up, self.down)[a:a + b])
            if self._first:
                self._buf = self._buf[self.step - ctx:]
                self._first = False
            else:
                self._buf = self._buf[self.step:]
        if not outs:
            return np.zeros(0, dtype=np.complex64)
        return np.concatenate(outs).astype(np.complex64)


def _bias_of(mode: str, mf: np.ndarray) -> float:
    """Timing-tone phase of the ideal (noise free) signal, in symbols: tau_true = tau_measured - bias."""
    g = np.convolve(mf, mf)  # overall pulse
    c = len(g) // 2
    g = g / g[c]
    n = np.arange(-12 * SPS, 12 * SPS + 1)
    idx = n + c

    def pulse_at(t):
        j = t + c
        out = np.zeros_like(t, dtype=np.float64)
        ok = (j >= 0) & (j < len(g))
        out[ok] = g[j[ok]]
        return out

    ks = np.arange(-12, 13)
    m = np.zeros(SPS)
    for ph in range(SPS):
        s_i = sum(pulse_at(np.array([ph - SPS * k]))[0] ** 2 for k in ks)
        qoff = SPS // 2 if mode == "oqpsk" else 0
        s_q = sum(pulse_at(np.array([ph - SPS * k - qoff]))[0] ** 2 for k in ks)
        m[ph] = s_i + s_q if mode == "qpsk" else s_i - s_q
    S = np.sum(m * np.exp(-2j * np.pi * np.arange(SPS) / SPS))
    return float(-np.angle(S) / (2 * np.pi))


class TimingSampler:
    """Symbol timing PLL + interpolator for one modulation type ('qpsk' or 'oqpsk')."""

    def __init__(self, mode: str, mf: np.ndarray, alpha: float = 0.25, beta: float = 0.02):
        self.mode = mode
        self.bias = _bias_of(mode, mf)
        self.alpha = alpha
        self.beta = beta
        self.buf = np.zeros(0, dtype=np.complex64)
        self.b0 = 0  # absolute sample index of buf[0]
        self.pos: Optional[float] = None
        self.period = float(SPS)
        self.tone_mag = 0.0
        self.err_var = 0.0

    def _measure(self, y: np.ndarray, n0: int) -> float:
        ph = np.exp(-2j * np.pi * (np.arange(len(y)) + n0) / SPS)
        if self.mode == "qpsk":
            m = y.real * y.real + y.imag * y.imag
        else:
            m = y.real * y.real - y.imag * y.imag
        S = np.dot(m, ph)
        self.tone_mag = float(abs(S) / (np.sum(np.abs(m)) + 1e-12))
        return float(-np.angle(S) / (2 * np.pi)) - self.bias

    def feed(self, y: np.ndarray, n0: int):
        """y: derotated block starting at absolute sample n0.  Returns (re, im) float32 arrays."""
        if len(self.buf) == 0:
            self.b0 = n0
        self.buf = np.concatenate([self.buf, y.astype(np.complex64)])
        tau = self._measure(y, n0)
        meas = (tau % 1.0) * SPS  # symbol instant, in samples modulo SPS
        if self.pos is None:
            self.pos = n0 + 2 * SPS + meas  # first instant after a couple of symbols of margin
        else:
            mid = n0 + len(y) / 2
            i_mid = round((mid - self.pos) / self.period)
            pos_mid = self.pos + self.period * i_mid
            e = (meas - pos_mid + SPS / 2) % SPS - SPS / 2  # samples, [-2, 2)
            e /= SPS  # symbols
            self.pos += self.alpha * e * SPS
            self.period += self.beta * e * SPS / (len(y) / SPS)
            self.period = min(max(self.period, SPS * 0.998), SPS * 1.002)
        return self._emit()

    def feed_blocks(self, lib, y: np.ndarray, n0: int, nb: int):
        """``feed`` of ``nb`` blocks in C."""
        if len(self.buf) == 0:
            self.b0 = n0
        buf = self.buf = np.concatenate([self.buf, y])
        room = int(len(buf) / (SPS * 0.998)) + 4
        re, im = np.empty(room, dtype=np.float32), np.empty(room, dtype=np.float32)
        st = np.array([self.pos or 0.0, self.period, self.pos is not None])
        n = lib.lrpt_timing(buf.ctypes.data, self.b0, n0, nb, len(y) // nb, self.mode == "oqpsk", self.bias, self.alpha, self.beta,
                            st.ctypes.data, re.ctypes.data, im.ctypes.data, room)
        assert n >= 0
        self.pos, self.period = float(st[0]), float(st[1])
        self._drop()
        return re[:n], im[:n]

    def _emit(self):
        extra = SPS // 2 if self.mode == "oqpsk" else 0
        last_ok = self.b0 + len(self.buf) - 1 - 2 - extra  # need floor(pos)+2 <= last sample
        if self.pos is None or last_ok < self.pos:
            return np.zeros(0, np.float32), np.zeros(0, np.float32)
        n = int((last_ok - self.pos) // self.period) + 1
        pos = self.pos + self.period * np.arange(n)
        re = self._interp(pos).real
        im = self._interp(pos + extra).imag
        self.pos = float(self.pos + self.period * n)
        self._drop()
        return re.astype(np.float32), im.astype(np.float32)

    def _drop(self):
        """Forget the samples that no later symbol needs."""
        drop = int(np.floor(self.pos)) - 2 - self.b0
        if drop > 0:
            self.buf = self.buf[drop:]
            self.b0 += drop

    def _interp(self, pos: np.ndarray) -> np.ndarray:
        i0 = np.floor(pos).astype(np.int64)
        mu = (pos - i0).astype(np.float32)
        j = i0 - self.b0
        b = self.buf
        x0, x1, x2, x3 = b[j - 1], b[j], b[j + 1], b[j + 2]
        cm1 = -mu * (mu - 1) * (mu - 2) / 6
        c0 = (mu + 1) * (mu - 1) * (mu - 2) / 2
        c1 = -(mu + 1) * mu * (mu - 2) / 2
        c2 = (mu + 1) * mu * (mu - 1) / 6
        return cm1 * x0 + c0 * x1 + c1 * x2 + c2 * x3


class Frontend:
    """IQ at ``fs`` -> soft symbols for the requested modulation modes."""

    def __init__(self, fs: float, symbol_rate: float = 72000.0, modes=("qpsk", "oqpsk"), max_cfo: float = 8000.0,
                 rolloff: float = 0.5, acq_samples: int = 1 << 17):
        self.fs = float(fs)
        self.symbol_rate = float(symbol_rate)
        self.fs_work = SPS * self.symbol_rate
        self.max_cfo = max_cfo
        self.acq_samples = acq_samples
        self.resampler = StreamResampler(self.fs, self.fs_work)
        self.mf = rrc_taps(rolloff)
        self._mf_fir = NativeFir(self.mf)
        self._mf_last = np.zeros(len(self.mf) - 1, dtype=np.complex64)       # the samples before the block
        self.all_modes = list(modes)
        self.modes = list(modes)
        self.samplers: Dict[str, TimingSampler] = {m: TimingSampler(m, self.mf) for m in self.modes}
        self.reset()

    def reset(self):
        self._pow = None
        self._acq_buf = []
        self._acq_len = 0
        self.acquired = False
        self.omega = 0.0  # rad / sample
        self.theta = 0.0
        self.cfo_hz = 0.0
        self.lock_metric = 0.0
        self._pending = np.zeros(0, dtype=np.complex64)
        self._n = 0  # absolute sample index of the next block start
        self.kp = 0.6
        self.ki = 0.6 ** 2 / 4
        self.modes = list(self.all_modes)
        for m in self.all_modes:
            self.samplers[m] = TimingSampler(m, self.mf)
        self._mf_last = np.zeros(len(self.mf) - 1, dtype=np.complex64)

    # ----------------------------------------------------------------------------------------------------
    def feed(self, iq: np.ndarray) -> Dict[str, tuple]:
        x = self.resampler.feed(iq)
        out = {m: ([], []) for m in self.modes}
        if len(x) == 0:
            return {m: (np.zeros(0, np.float32), np.zeros(0, np.float32)) for m in self.modes}
        x = x.astype(np.complex64)
        p = float(np.mean(x.real ** 2 + x.imag ** 2)) + 1e-20
        self._pow = p if self._pow is None else 0.9 * self._pow + 0.1 * p
        x = x / np.float32(np.sqrt(self._pow))
        past = len(self._mf_last)
        x = np.concatenate((self._mf_last, x))
        self._mf_last = x[len(x) - past:]
        lib = native.get("dsp")
        if lib:
            y = self._mf_fir.run(lib, x, past, 1, len(x) - past)
        else:
            y = signal.lfilter(self.mf, 1.0, x.astype(np.complex128))[past:].astype(np.complex64)
        if not self.acquired:
            self._acq_buf.append(y)
            self._acq_len += len(y)
            if self._acq_len < self.acq_samples:
                return {m: (np.zeros(0, np.float32), np.zeros(0, np.float32)) for m in self.modes}
            allx = np.concatenate(self._acq_buf)
            self._acq_buf = []
            self._acquire(allx[:self.acq_samples])
            y = allx
            self.acquired = True
        y = np.concatenate([self._pending, y])
        nb = len(y) // BLOCK
        lib = native.get("lrpt") if nb else None
        if lib:
            d = self._track_blocks(lib, y[:nb * BLOCK], nb)
            for m in self.modes:
                re, im = self.samplers[m].feed_blocks(lib, d, self._n, nb)
                out[m][0].append(re)
                out[m][1].append(im)
            self._n += nb * BLOCK
        for i in range(0 if lib else nb):
            blk = y[i * BLOCK:(i + 1) * BLOCK]
            d = self._track(blk)
            for m in self.modes:
                re, im = self.samplers[m].feed(d, self._n)
                out[m][0].append(re)
                out[m][1].append(im)
            self._n += BLOCK
        self._pending = y[nb * BLOCK:]
        return {m: (np.concatenate(out[m][0]) if out[m][0] else np.zeros(0, np.float32),
                    np.concatenate(out[m][1]) if out[m][1] else np.zeros(0, np.float32)) for m in self.modes}

    # ----------------------------------------------------------------------------------------------------
    def _acquire(self, x: np.ndarray):
        """Coarse CFO from the fourth-power spectral line."""
        x = x.astype(np.complex64)
        n = len(x)
        w = np.hanning(n).astype(np.float32)
        x4 = (x * x) ** 2 * w
        spec = np.abs(np.fft.fft(x4)) ** 2
        freqs = np.fft.fftfreq(n, 1.0 / self.fs_work)  # frequencies of x^4 = 4 * cfo
        lim = 4 * self.max_cfo
        mask = np.abs(freqs) <= lim
        s = np.where(mask, spec, 0.0)
        k = int(np.argmax(s))
        # parabolic interpolation on log magnitude
        a, b, c = (np.log(s[(k + d) % n] + 1e-30) for d in (-1, 0, 1))
        den = a - 2 * b + c
        delta = 0.5 * (a - c) / den if den != 0 else 0.0
        f4 = (k + delta) * self.fs_work / n
        if k + delta > n / 2:
            f4 -= self.fs_work
        self.cfo_hz = f4 / 4.0
        self.omega = 2 * np.pi * self.cfo_hz / self.fs_work
        self.theta = 0.0

    def _track_blocks(self, lib, y: np.ndarray, nb: int) -> np.ndarray:
        """``_track`` of ``nb`` blocks in C."""
        y, d = np.ascontiguousarray(y, dtype=np.complex64), np.empty(len(y), dtype=np.complex64)
        st = np.array([self.theta, self.omega, self.lock_metric])
        lib.lrpt_track(y.ctypes.data, nb, BLOCK, st.ctypes.data, self.kp, self.ki, d.ctypes.data)
        self.theta, self.omega, self.lock_metric = st.tolist()
        self.cfo_hz = self.omega * self.fs_work / (2 * np.pi)
        return d

    def _track(self, blk: np.ndarray) -> np.ndarray:
        n = np.arange(len(blk), dtype=np.float64)
        rot = np.exp(-1j * (self.theta + self.omega * n)).astype(np.complex64)
        d = blk * rot
        d2 = d * d
        d4 = d2 * d2
        S = d4.sum()
        mag = float(np.sum(np.abs(d4))) + 1e-20
        self.lock_metric = 0.9 * self.lock_metric + 0.1 * float(abs(S) / mag)
        e = float(np.angle(-S)) / 4.0
        self.theta += self.omega * len(blk) + self.kp * e
        self.omega += self.ki * e / len(blk)
        self.cfo_hz = self.omega * self.fs_work / (2 * np.pi)
        return d
