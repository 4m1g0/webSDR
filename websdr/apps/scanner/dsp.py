"""Scanner DSP: per-channel SNR from one FFT of a capture window, streaming audio resampler, CTCSS detection and the
voice-activity gate used before transcription.  Built on the analyzer's `StepAnalyzer` and `effective_averages`."""
from __future__ import annotations

import math

import numpy as np
from scipy.stats import gamma as _gamma

from ..fm.dsp import Demodulator, Resampler, lowpass_taps
from ..sweep.dsp import StepAnalyzer, dwell_samples, effective_averages, to_u8

FFT_SIZE = 1024
USABLE_FRAC = 0.75
CTCSS_TONES = (67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9, 114.8,
               118.8, 123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 162.2, 167.9, 173.8, 179.9, 186.2, 192.8,
               203.5, 210.7, 218.1, 225.7, 233.6, 241.8, 250.3)


class ChannelMeter:
    """SNR of channels inside one capture window.  ``measure(iq, offsets_hz, bws_hz)`` returns, per channel, the power
    in its bandwidth over the noise power expected in the same bandwidth (dB), plus the window's spectrum (dBFS)."""

    def __init__(self, sample_rate: float, fft_size: int = FFT_SIZE) -> None:
        self.fs = float(sample_rate)
        self.nfft = fft_size
        self.bin_hz = self.fs / fft_size
        self.an = StepAnalyzer(fft_size, int(fft_size * USABLE_FRAC) // 2 * 2)
        self._q: dict[int, float] = {}
        self.floor_db = -130.0              # last noise floor estimate, dB per bin

    def _noise_ratio(self, n_samples: int) -> float:
        k = n_samples
        r = self._q.get(k)
        if r is None:
            navg = effective_averages(n_samples, self.nfft)
            r = self._q[k] = float(_gamma.ppf(0.25, navg) / navg)        # 25th percentile / mean of the bin power
        return r

    def measure(self, iq: np.ndarray, offsets_hz, bws_hz):
        db = self.an.spectrum(iq)                                           # fftshifted, nfft values
        lo = self.an.lo
        usable = db[lo:lo + self.an.usable_bins].copy()
        c = self.nfft // 2
        mid = c - lo
        usable[max(0, mid - 2):mid + 3] = np.nan                            # DC spike
        q25 = float(np.nanpercentile(usable, 25))
        floor = q25 - 10.0 * math.log10(self._noise_ratio(len(iq)))        # mean noise power per bin
        self.floor_db = floor
        p = 10.0 ** (db / 10.0)
        snrs, powers = [], []
        for off, bw in zip(offsets_hz, bws_hz):
            a = (off - bw / 2) / self.bin_hz + c
            b = (off + bw / 2) / self.bin_hz + c
            i0, i1 = int(math.floor(a)), int(math.ceil(b))
            i0, i1 = max(0, i0), min(self.nfft, i1)
            if i1 <= i0:
                snrs.append(-99.0)
                powers.append(-130.0)
                continue
            w = np.ones(i1 - i0)
            w[0] -= a - math.floor(a)
            w[-1] -= math.ceil(b) - b
            tot = float((p[i0:i1] * np.maximum(w, 0.0)).sum())
            nb = max(1.0, float(w.sum()))
            snrs.append(10.0 * math.log10(max(tot, 1e-20) / (nb * 10.0 ** (floor / 10.0))))
            powers.append(10.0 * math.log10(max(tot, 1e-20)))
        return snrs, powers, usable

    def window_samples(self, dwell_ms: float = 16.0) -> int:
        return dwell_samples(self.fs, self.nfft, dwell_ms)

    def spectrum_u8(self, usable: np.ndarray, width: int = 512) -> np.ndarray:
        """Spectrum decimated (max-hold) to ``width`` bins in the 'W' wire scale (dB = -130 + v/2)."""
        u = np.asarray(usable, dtype=np.float32)
        bad = ~np.isfinite(u)
        if bad.any():                                   # the DC spike bins: interpolate across them
            ok = ~bad
            u = np.interp(np.arange(len(u)), np.flatnonzero(ok), u[ok]).astype(np.float32) if ok.any() else np.full(len(u), -130.0, np.float32)
        n = len(u) // width * width
        if n >= width:
            u = u[:n].reshape(width, -1).max(axis=1)
        return to_u8(u)


class _TwoStage:
    def __init__(self, first, second) -> None:
        self.first, self.second = first, second

    def process(self, x):
        return self.second.process(self.first.process(x))


class ChannelDemodulator(Demodulator):
    """The FM app's `Demodulator` with a sharper channel filter (pass bw/2, stop bw/2 + 5 kHz) after its decimator, ahead
    of the discriminator: the stock stage-1 filter lets the whole decimated band (+-48 kHz) through, which is fine for
    listening but makes weak narrowband FM click (threshold effect) and lets neighbours in.  WFM is left alone."""

    def configure(self, mode=None, bandwidth_hz=None):
        super().configure(mode, bandwidth_hz)
        if self.mode != "wfm":
            bw = self.bandwidth_hz
            sharp = Resampler(lowpass_taps(self._fs1, 0.5 * bw, 0.5 * bw + 5000.0, atten=50.0), 1, 1)
            self._dec1 = _TwoStage(self._dec1, sharp)


class AudioDownsampler:
    """48 kHz float audio -> 16 kHz or 8 kHz int16, streaming."""

    def __init__(self, rate: int = 16000, in_rate: int = 48000, highpass_hz: float = 0.0) -> None:
        down = in_rate // rate
        self._sos = self._zi = None
        if highpass_hz > 0:                      # removes CTCSS / DCS sub-tones and DC
            from scipy import signal
            self._sos = signal.butter(3, highpass_hz, "highpass", fs=in_rate, output="sos")
            self._zi = np.zeros((self._sos.shape[0], 2))
        if in_rate % rate:
            raise ValueError("rate must divide the input rate")
        self.rate, self._rs = rate, None
        if down > 1:
            self._rs = Resampler(lowpass_taps(in_rate, 0.42 * rate, 0.5 * rate - 150.0, atten=55.0), 1, down)

    def process(self, x: np.ndarray) -> np.ndarray:
        if self._sos is not None and len(x):
            from scipy import signal
            x, self._zi = signal.sosfilt(self._sos, x.astype(np.float64), zi=self._zi)
        y = self._rs.process(x.astype(np.float32, copy=False)) if self._rs is not None else x
        return np.clip(y * 32767.0, -32768, 32767).astype("<i2")


def resample_to_16k(pcm: np.ndarray, rate: int) -> np.ndarray:
    """int16 / float PCM at ``rate`` -> float32 [-1, 1] at 16 kHz (for the transcribers)."""
    x = np.asarray(pcm)
    x = x.astype(np.float32) / 32768.0 if x.dtype.kind in "iu" else x.astype(np.float32)
    if rate == 16000:
        return x
    from scipy import signal
    g = math.gcd(16000, int(rate))
    return signal.resample_poly(x, 16000 // g, int(rate) // g).astype(np.float32)


def detect_ctcss(audio48k: np.ndarray, min_ratio: float = 25.0) -> float | None:
    """CTCSS tone (Hz) in demodulated audio (before any high-pass), or None.  Needs >= 3 s.  A sub-audible tone is
    continuous: in every 1 s block the power at a standard tone must be ``min_ratio`` times the median power around it
    (5-40 Hz away), and the best tone is the one with the highest *minimum* over the blocks, which rejects the pitch
    harmonics of speech (they come and go and move)."""
    x = np.asarray(audio48k, dtype=np.float32)
    if len(x) < 3 * 48000:
        return None
    from scipy import signal
    raw = signal.resample_poly(x[: 48000 * 6], 1, 24).astype(np.float64)     # 2 kHz
    nb = len(raw) // 2000
    raw = raw[: nb * 2000]
    y = raw.reshape(nb, 2000)
    y = (y - y.mean(axis=1, keepdims=True)) * np.hanning(2000)
    t = np.arange(2000) / 2000.0
    probe = np.arange(40.0, 320.0, 0.5)
    pw = np.abs(np.exp(-2j * np.pi * np.outer(probe, t)) @ y.T) ** 2         # (freq, block)
    best, bf = 0.0, None
    for f in CTCSS_TONES:
        k = int(round((f - 40.0) / 0.5))
        peak = pw[k - 1:k + 2].max(axis=0)
        far = (np.abs(probe - f) >= 5.0) & (np.abs(probe - f) <= 40.0)
        ref = np.median(pw[far], axis=0) + 1e-20
        r = float((peak / ref).min())
        if r > best:
            best, bf = r, f
    if best < min_ratio or bf is None:
        return None
    # steadiness: a CTCSS tone does not pause, the amplitude of the candidate in 0.2 s blocks stays near its median
    z = raw.reshape(-1, 400)
    ph = np.exp(-2j * np.pi * bf * np.arange(400) / 2000.0)
    amp = np.abs(z @ ph)
    return bf if amp.min() >= 0.4 * float(np.median(amp)) else None


# ------------------------------------------------------------------------------------------------- voice gate
def voice_gate(x16k: np.ndarray, min_voiced_s: float = 0.5) -> tuple[bool, dict]:
    """Is there something speech-like in this audio?  Frames of 30 ms count as voiced when they are well above the noise
    floor (10th percentile of the frame energies) and not noise-like (spectral flatness of 150-3800 Hz < 0.45).
    Returns ``(ok, info)``.  A heuristic gate against Whisper hallucinating on noise, not a speech detector."""
    x = np.asarray(x16k, dtype=np.float32)
    n = 480
    nf = len(x) // n
    info = {"duration_s": round(len(x) / 16000.0, 2), "voiced_s": 0.0, "flatness": None, "snr_db": 0.0}
    if nf < 4:
        return False, info
    fr = x[: nf * n].reshape(nf, n)
    sp = np.abs(np.fft.rfft(fr * np.hanning(n), axis=1)) ** 2
    fr_hz = np.fft.rfftfreq(n, 1 / 16000.0)
    b = (fr_hz >= 150) & (fr_hz <= 3800)
    s = sp[:, b] + 1e-20
    edb = 10 * np.log10(s.sum(axis=1) / n ** 2 + 1e-12)          # energy in the voice band only (CTCSS / hum excluded)
    floor = float(np.percentile(edb, 10))
    info["snr_db"] = round(float(np.percentile(edb, 90)) - floor, 1)
    loud = edb > max(floor + 9.0, -75.0)
    flat = np.exp(np.log(s).mean(axis=1)) / s.mean(axis=1)
    voiced = loud & (flat < 0.45)
    info["flatness"] = round(float(np.median(flat[loud])) if loud.any() else 1.0, 3)
    info["voiced_s"] = round(float(voiced.sum()) * n / 16000.0, 2)
    return info["voiced_s"] >= min_voiced_s, info
