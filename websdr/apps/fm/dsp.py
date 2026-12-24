"""DSP for the FM app: spectrum analyzer and per-client demodulator.

Pure numpy/scipy, stateful, no I/O.  Everything that filters keeps its state
across blocks, so feeding one big block or many small ones gives (almost) the
same samples.

* ``SpectrumAnalyzer`` -- Hann FFT, averaged, smoothed, mapped to uint8
  (``dB = -130 + v * 0.5``), FFT-shifted (index nbins/2 is the centre).
* ``Demodulator`` -- software VFO inside the captured band: mixer with
  continuous phase -> decimating FIR -> WFM (+stereo) / NFM (+squelch) / AM / USB / LSB ->
  48 kHz audio.  SSB uses the phase (analytic signal) method: a one-sided complex band-pass at the VFO (the suppressed carrier,
  i.e. the dial frequency) selects the wanted sideband, the real part is the audio, a slow AGC levels it.  In WFM the demodulator also owns an ``RdsDecoder`` (``rds``) fed with the MPX; the MPX of the last block is
  available as ``last_mpx`` (no copy) at ``mpx_rate``.
"""
from __future__ import annotations

import math
from fractions import Fraction

import numpy as np
from scipy import fft as sfft
from scipy import signal

from ... import native
from ...dsp import FirDecimator, NativeFir
from .rds import RdsDecoder

AUDIO_RATE = 48000
DB_FLOOR = -130.0
DB_STEP = 0.5
NBINS = 1024

PILOT_HZ = 19000.0
WFM_DEVIATION = 75000.0
MODES = ("wfm", "nfm", "am", "usb", "lsb")
DEFAULT_BANDWIDTH = {"wfm": 200000.0, "nfm": 12500.0, "am": 10000.0, "usb": 2400.0, "lsb": 2400.0}
SSB_MODES = ("usb", "lsb")
SSB_LOW_CUT_HZ = 300.0           # lower edge of the SSB audio passband; the upper edge is the bandwidth
SSB_TAPS = 255
SSB_AGC_MAX = 2000.0             # maximum AGC gain (66 dB)
SSB_AGC_TARGET = 0.5             # audio peak the AGC aims at


# ---------------------------------------------------------------- filters

def lowpass_taps(fs: float, pass_hz: float, stop_hz: float, atten: float = 60.0,
                 max_taps: int = 4001) -> np.ndarray:
    """Kaiser low-pass FIR (odd length) with the given pass/stop edges."""
    stop_hz = min(stop_hz, fs / 2 * 0.98)
    pass_hz = min(pass_hz, stop_hz * 0.9)
    width = (stop_hz - pass_hz) / (fs / 2)
    n, beta = signal.kaiserord(atten, width)
    n = min(max(n, 15), max_taps) | 1
    return signal.firwin(n, (pass_hz + stop_hz) / 2, window=("kaiser", beta), fs=fs)


class Resampler:
    """Stateful polyphase rational resampler / decimator (up/down, FIR taps
    designed at the *upsampled* rate).

    Input is processed in chunks that are a multiple of ``down`` so the output
    grid stays aligned from call to call; the remainder is kept for later.
    Works on real or complex input.
    """

    def __init__(self, taps, up: int = 1, down: int = 1):
        self.up, self.down = int(up), int(down)
        self.h = (np.asarray(taps, dtype=np.float32) * self.up).astype(np.float32)
        hist = -(-len(self.h) // self.up)
        self.hist = -(-hist // self.down) * self.down
        self._start = self.up * self.hist // self.down
        self._buf: np.ndarray | None = None
        self._native = NativeFir(self.h, self.up)
        self._fast: FirDecimator | None = None        # complex input, plain decimation
        self.delay = (len(self.h) - 1) / 2 / self.up  # group delay, input samples

    def process(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x)
        if self._buf is None:
            dt = np.complex64 if np.iscomplexobj(x) else np.float32
            self._buf = np.zeros(self.hist, dtype=dt)
            if dt is np.complex64 and self.up == 1 and len(self.h) >= 16:
                self._fast = FirDecimator(self.h, self.down)
        buf = np.concatenate((self._buf, x.astype(self._buf.dtype, copy=False)))
        n = (len(buf) - self.hist) // self.down * self.down
        if n <= 0:
            self._buf = buf
            return np.zeros(0, dtype=buf.dtype)
        if self._fast is not None:
            self._buf = buf[n:]
            return self._fast.run(buf, self.hist, n // self.down)
        lib = native.get("dsp")
        if lib:
            self._buf = buf[n:]
            return self._native.run(lib, buf[: self.hist + n], self.up * self.hist, self.down, self.up * n // self.down)
        y = signal.upfirdn(self.h, buf[: self.hist + n], self.up, self.down)
        out = y[self._start: self._start + self.up * n // self.down]
        self._buf = buf[n:]
        return out.astype(buf.dtype, copy=False)


def _db(power: float) -> float:
    return 10.0 * math.log10(power + 1e-13)


# --------------------------------------------------------------- spectrum

class SpectrumAnalyzer:
    """IQ block -> ``nbins`` uint8 spectrum line (``dB = -130 + v * 0.5``)."""

    def __init__(self, sample_rate: float, nbins: int = NBINS,
                 smoothing: float = 0.5, max_segments: int = 48):
        self.sample_rate = float(sample_rate)
        self.nbins = int(nbins)
        self.smoothing = float(smoothing)
        self.max_segments = int(max_segments)
        self.window = signal.windows.hann(self.nbins, sym=False).astype(np.float32)
        self._norm = float(self.window.sum()) ** 2
        self.db: np.ndarray | None = None

    def reset(self, sample_rate: float | None = None) -> None:
        if sample_rate is not None:
            self.sample_rate = float(sample_rate)
        self.db = None

    def process(self, iq: np.ndarray) -> np.ndarray | None:
        """Return the uint8 line for this block (None if the block is too short)."""
        nseg = len(iq) // self.nbins
        if nseg == 0:
            return None if self.db is None else self.to_u8(self.db)
        seg = np.asarray(iq[: nseg * self.nbins], dtype=np.complex64).reshape(nseg, self.nbins)
        if nseg > self.max_segments:
            seg = seg[np.linspace(0, nseg - 1, self.max_segments).astype(int)]
        spec = sfft.fft(seg * self.window, axis=1)
        psd = (spec.real ** 2 + spec.imag ** 2).mean(axis=0) / self._norm
        db = 10.0 * np.log10(psd + 1e-20)
        db = np.fft.fftshift(db).astype(np.float32)
        if self.db is None or self.smoothing <= 0:
            self.db = db
        else:
            self.db = self.smoothing * self.db + (1.0 - self.smoothing) * db
        return self.to_u8(self.db)

    @staticmethod
    def to_u8(db: np.ndarray) -> np.ndarray:
        return np.clip((db - DB_FLOOR) / DB_STEP, 0, 255).astype(np.uint8)

    @staticmethod
    def from_u8(line: np.ndarray) -> np.ndarray:
        return DB_FLOOR + np.asarray(line, dtype=np.float32) * DB_STEP

    def bin_freq(self, k: int) -> float:
        """Offset in Hz from the centre of (shifted) bin ``k``."""
        return (k - self.nbins // 2) * self.sample_rate / self.nbins


# ------------------------------------------------------------ demodulator

class Demodulator:
    """One listener: VFO offset inside the captured band -> 48 kHz audio.

    ``process(iq)`` returns float32 audio in [-1, 1]-ish: shape ``(n, 2)`` for
    WFM (mono stations come out as dual mono, so the channel count never
    flips) and ``(n,)`` for NFM / AM.  After each call ``level_db`` (channel
    power, dBFS), ``stereo`` (pilot locked) and ``squelch_open`` are updated.
    """

    def __init__(self, sample_rate: float, mode: str = "wfm", offset_hz: float = 0.0,
                 bandwidth_hz: float | None = None, squelch_db: float | None = None,
                 deemph_us: float = 50.0):
        self.sample_rate = float(sample_rate)
        self.offset_hz = float(offset_hz)
        self.squelch_db = squelch_db
        self.deemph_us = float(deemph_us)
        self.level_db = -130.0
        self.stereo = False
        self.squelch_open = True
        self.mode = "wfm"
        self.bandwidth_hz = DEFAULT_BANDWIDTH["wfm"]
        self._agc_gain: float | None = None
        self._phase = 0.0            # mixer phase, radians (continuous)
        self._rot: tuple | None = None  # cache (n, offset) -> rotator
        self._hold = 0.0
        self.rds_enabled = True
        self.rds: RdsDecoder | None = None
        self.last_mpx: np.ndarray | None = None   # WFM discriminator output of the last block (1.0 = 75 kHz), not copied
        self.mpx_rate = 0.0
        self.configure(mode=mode, bandwidth_hz=bandwidth_hz)

    # ---- configuration -------------------------------------------------
    def set_offset(self, hz: float) -> None:
        self.offset_hz = float(hz)

    def set_sample_rate(self, sample_rate: float) -> None:
        self.sample_rate = float(sample_rate)
        self.configure()

    def configure(self, mode: str | None = None, bandwidth_hz: float | None = None) -> None:
        """(Re)build the filter chain; resets filter state."""
        if mode is not None:
            if mode not in MODES:
                raise ValueError(f"unknown mode {mode!r}")
            if mode != self.mode:
                bandwidth_hz = bandwidth_hz or DEFAULT_BANDWIDTH[mode]
            self.mode = mode
        if bandwidth_hz:
            self.bandwidth_hz = float(bandwidth_hz)
        fs, bw = self.sample_rate, self.bandwidth_hz
        wide = self.mode == "wfm"
        ssb = self.mode in SSB_MODES
        target = max(1.25 * bw, 192000.0) if wide else max(96000.0, 2.5 * bw)
        self._m1 = max(1, int(fs // target))
        self._fs1 = fs / self._m1
        pass1 = bw * 1.1 + 200.0 if ssb else bw / 2      # SSB: one-sided, so the channel filter must cover the whole passband
        stop1 = max(self._fs1 - pass1, pass1 * 1.2)
        self._dec1 = Resampler(lowpass_taps(fs, pass1, stop1), 1, self._m1)
        self._prev = np.complex64(1)        # discriminator state
        self._dc = None                      # AM carrier estimate (filter state)
        self._am_pre = np.zeros(0, dtype=np.float32)
        self._am_a = 1.0 - math.exp(-1.0 / (self._fs1 * 0.3))   # carrier tracking, tau 0.3 s
        self._gate = 1.0
        self._st_gain = 0.0
        self._n1 = 0                         # samples at fs1 (pilot oscillator)
        self._pilot_amp = 0.0
        self._pilot_last: tuple | None = None
        self._kp = 0
        self._zi: np.ndarray | None = None
        self.mpx_rate = self._fs1
        self.last_mpx = None
        self.rds = RdsDecoder(self._fs1) if wide and self.rds_enabled and self._fs1 >= 125000.0 else None
        frac = Fraction(AUDIO_RATE * self._m1, int(round(fs)))
        up, down = frac.numerator, frac.denominator
        self._agc_gain = None
        if ssb:
            n = np.arange(SSB_TAPS) - SSB_TAPS // 2
            sign = 1.0 if self.mode == "usb" else -1.0
            half = max(50.0, (bw - SSB_LOW_CUT_HZ) / 2.0)
            lp = signal.firwin(SSB_TAPS, half, window=("kaiser", 7.0), fs=self._fs1)
            self._ssb_h = (lp * np.exp(1j * 2 * math.pi * sign * (half + SSB_LOW_CUT_HZ) * n / self._fs1)).astype(np.complex64)
            self._ssb_zi = np.zeros(SSB_TAPS - 1, dtype=np.complex64)
            self._ssb_skip = SSB_TAPS // 2                      # FIR group delay, dropped so the output starts at sample 0
            self._rs_mono = Resampler(lowpass_taps(self._fs1 * up, 0.45 * AUDIO_RATE if bw > 8000 else 4500.0, 0.5 * AUDIO_RATE),
                                      up, down)
        elif wide:
            h = lowpass_taps(self._fs1 * up, 15000.0, 19500.0, atten=55.0)
            self._rs_mono = Resampler(h, up, down)
            self._rs_diff = Resampler(h, up, down)
            self._mp = max(1, int(self._fs1 // 4000))          # pilot decimation
            hp = lowpass_taps(self._fs1, 300.0, self._fs1 / self._mp - 300.0, atten=50.0)
            self._rs_pilot = Resampler(hp, 1, self._mp)
        else:
            pa, sa = 0.4 * bw, min(0.7 * bw, 22000.0)
            h = lowpass_taps(self._fs1 * up, min(pa, sa * 0.8), sa)
            self._rs_mono = Resampler(h, up, down)

    def reset_rds(self) -> None:
        if self.rds is not None:
            self.rds.reset()

    def set_rds(self, enabled: bool) -> None:
        self.rds_enabled = bool(enabled)
        if not enabled:
            self.rds = None
        elif self.rds is None and self.mode == "wfm" and self._fs1 >= 125000.0:
            self.rds = RdsDecoder(self._fs1)

    # ---- helpers -------------------------------------------------------
    def _mix(self, iq: np.ndarray) -> np.ndarray:
        n = len(iq)
        iq = np.asarray(iq, dtype=np.complex64)
        if self.offset_hz == 0.0:
            return iq
        lib = native.get("dsp")
        if lib:
            iq, out = np.ascontiguousarray(iq), np.empty(n, dtype=np.complex64)
            w = -2.0 * math.pi * self.offset_hz / self.sample_rate
            lib.dsp_mix(iq.ctypes.data, n, self._phase, w, out.ctypes.data)
            self._phase = (self._phase + w * n) % (2.0 * math.pi)
            return out
        key = (n, self.offset_hz, self.sample_rate)
        if self._rot is None or self._rot[0] != key:
            w = -2.0 * math.pi * self.offset_hz / self.sample_rate
            self._rot = (key, np.exp(1j * w * np.arange(n)).astype(np.complex64))
        out = iq * self._rot[1]
        out *= np.complex64(np.exp(1j * self._phase))
        w = -2.0 * math.pi * self.offset_hz / self.sample_rate
        self._phase = (self._phase + w * n) % (2.0 * math.pi)
        return out

    def _discriminator(self, y: np.ndarray, full_scale_hz: float) -> np.ndarray:
        lib = native.get("dsp")
        if lib:
            y, prev, out = np.ascontiguousarray(y, dtype=np.complex64), np.array([self._prev], dtype=np.complex64), np.empty(len(y), dtype=np.float32)
            lib.dsp_fm(y.ctypes.data, len(y), prev.ctypes.data, self._fs1 / (2.0 * math.pi * full_scale_hz), out.ctypes.data)
            self._prev = prev[0]
            return out
        yy = np.concatenate((np.array([self._prev], dtype=np.complex64), y))
        self._prev = yy[-1]
        d = np.angle(yy[1:] * np.conj(yy[:-1]))
        return (d * (self._fs1 / (2.0 * math.pi * full_scale_hz))).astype(np.float32)

    def _deemph(self, x: np.ndarray) -> np.ndarray:
        if self.deemph_us <= 0:
            return x
        a = 1.0 - math.exp(-1.0 / (AUDIO_RATE * self.deemph_us * 1e-6))
        if self._zi is None or self._zi.shape[-1] != x.shape[-1]:
            self._zi = np.zeros((1,) + x.shape[1:], dtype=np.float64)
        y, self._zi = signal.lfilter([a], [1.0, a - 1.0], x, axis=0, zi=self._zi)
        return y.astype(np.float32)

    def _squelch(self, n: int) -> np.ndarray | None:
        """Gate ramp for this block (None = fully open, no work)."""
        if self.squelch_db is None:
            self.squelch_open = True
            target = 1.0
        else:
            thr = self.squelch_db - (2.0 if self.squelch_open else 0.0)
            if self.level_db > thr:
                self.squelch_open = True
                self._hold = 0.15
            elif self._hold > 0:
                self._hold -= n / AUDIO_RATE
            else:
                self.squelch_open = False
            target = 1.0 if self.squelch_open else 0.0
        if target == 1.0 and self._gate == 1.0:
            return None
        ramp = np.linspace(self._gate, target, n, dtype=np.float32) if n else np.zeros(0, np.float32)
        self._gate = target
        return ramp

    # ---- main entry ----------------------------------------------------
    def process(self, iq: np.ndarray) -> np.ndarray:
        y = self._dec1.process(self._mix(iq))
        if len(y):
            self.level_db = _db(float((y.real ** 2 + y.imag ** 2).mean()))
        if self.mode == "wfm":
            out = self._wfm(y)
        elif self.mode == "nfm":
            out = self._rs_mono.process(self._discriminator(y, self.bandwidth_hz / 2.5)) * 0.9
            out = self._gated(out)
        elif self.mode in SSB_MODES:
            out = self._gated(self._ssb(y))
        else:
            out = self._gated(self._am(y))
        return out.astype(np.float32, copy=False)

    def _gated(self, out: np.ndarray) -> np.ndarray:
        g = self._squelch(len(out))
        return out if g is None else out * g

    def _am(self, y: np.ndarray) -> np.ndarray:
        env = np.abs(y).astype(np.float32)
        if self._dc is None:                                  # wait for enough samples to seed the carrier estimate
            env = np.concatenate((self._am_pre, env))
            if len(env) < 4096:
                self._am_pre = env
                return self._rs_mono.process(env[:0])
            self._am_pre = env[:0]
            self._dc = np.array([(1.0 - self._am_a) * float(env[:4096].mean())])
        if len(env):
            dc, self._dc = signal.lfilter([self._am_a], [1.0, self._am_a - 1.0], env, zi=self._dc)
            env = (env - dc) / (dc + 1e-9)
        return self._rs_mono.process(env.astype(np.float32))

    def _ssb(self, y: np.ndarray) -> np.ndarray:
        if not len(y):
            return np.zeros(0, dtype=np.float32)
        z, self._ssb_zi = signal.lfilter(self._ssb_h, 1.0, y, zi=self._ssb_zi)
        z = z.astype(np.complex64, copy=False)
        if self._ssb_skip:
            k = min(self._ssb_skip, len(z))
            z, self._ssb_skip = z[k:], self._ssb_skip - k
        if not len(z):
            return np.zeros(0, dtype=np.float32)
        self.level_db = _db(float((z.real ** 2 + z.imag ** 2).mean()))     # power of the selected sideband only
        return self._agc(self._rs_mono.process(z.real.astype(np.float32)))

    def _agc(self, x: np.ndarray) -> np.ndarray:
        """Block AGC: fast attack, ~1 s release, gain ramped inside the block."""
        n = len(x)
        if not n:
            return x
        target = min(SSB_AGC_MAX, SSB_AGC_TARGET / (float(np.abs(x).max()) + 1e-9))
        g0 = target if self._agc_gain is None else self._agc_gain
        if target < g0:
            g1 = target
        else:
            g1 = g0 + (target - g0) * (1.0 - math.exp(-n / AUDIO_RATE / 1.0))
        self._agc_gain = g1
        return x * np.linspace(g0, g1, n, dtype=np.float32)

    def process_rds(self, iq: np.ndarray) -> None:
        """WFM without audio: only the channel filter, the level and the RDS decoder run (no stereo / resampling)."""
        y = self._dec1.process(self._mix(iq))
        if len(y):
            self.level_db = _db(float((y.real ** 2 + y.imag ** 2).mean()))
        if self.mode == "wfm" and self.rds is not None and len(y):
            comp = self._discriminator(y, WFM_DEVIATION)
            self.last_mpx = comp
            self.rds.process(comp)

    def _wfm(self, y: np.ndarray) -> np.ndarray:
        comp = self._discriminator(y, WFM_DEVIATION)
        self.last_mpx = comp
        if self.rds is not None:
            self.rds.process(comp)
        n = len(comp)
        # --- pilot tracking: mix 19 kHz down, narrow low-pass, phase estimate
        lib = native.get("dsp")
        if lib:
            w, psi0 = 2.0 * math.pi * PILOT_HZ / self._fs1, 2.0 * math.pi * ((self._n1 * PILOT_HZ / self._fs1) % 1.0)
            z = np.empty(n, dtype=np.complex64)
            lib.dsp_mix_real(comp.ctypes.data, n, -psi0, -w, z.ctypes.data)
        else:
            idx = self._n1 + np.arange(n, dtype=np.float64)
            psi = 2.0 * math.pi * ((idx * PILOT_HZ / self._fs1) % 1.0)
            z = comp * np.exp(-1j * psi).astype(np.complex64)
        zp = self._rs_pilot.process(z)
        if len(zp):
            amp = 2.0 * float(np.abs(zp).mean())
            self._pilot_amp = amp if self._pilot_amp == 0 else 0.7 * self._pilot_amp + 0.3 * amp
        tt = pp = np.zeros(1)
        if len(zp):
            t = (self._kp + np.arange(len(zp))) * self._mp - self._rs_pilot.delay
            ph = np.angle(zp)
            if self._pilot_last:
                ph = np.unwrap(np.concatenate(([self._pilot_last[1]], ph)))[1:]
                tt = np.concatenate(([self._pilot_last[0]], t))
                pp = np.concatenate(([self._pilot_last[1]], ph))
            else:
                ph = np.unwrap(ph)
                tt, pp = t, ph
            self._pilot_last = (float(t[-1]), float(ph[-1]))
            self._kp += len(zp)
        elif self._pilot_last:
            pp = np.array([self._pilot_last[1]])
        if lib:
            tt, pp, sub = np.asarray(tt - self._n1, dtype=np.float64), np.asarray(pp, dtype=np.float64), np.empty(n, dtype=np.float32)
            lib.dsp_stereo(comp.ctypes.data, n, psi0, w, tt.ctypes.data, pp.ctypes.data, len(tt), sub.ctypes.data)
        else:
            sub = comp * (-2.0 * np.sin(2.0 * (psi + np.interp(idx, tt, pp)))).astype(np.float32)
        self._n1 += n
        mono = self._rs_mono.process(comp)
        diff = self._rs_diff.process(sub)
        # --- stereo decision with hysteresis, cross-faded
        if self.stereo:
            self.stereo = self._pilot_amp > 0.02
        else:
            self.stereo = self._pilot_amp > 0.04
        target = 1.0 if self.stereo else 0.0
        m = len(mono)
        g = np.linspace(self._st_gain, target, m, dtype=np.float32) if m else np.zeros(0, np.float32)
        self._st_gain = target
        k = 1.0 / 0.9
        mid = mono * (1.0 + g * (k - 1.0))
        side = diff * (g * k)
        out = np.stack((mid + side, mid - side), axis=1)
        out = self._deemph(out) * 0.8
        gate = self._squelch(len(out))
        return out if gate is None else out * gate[:, None]
