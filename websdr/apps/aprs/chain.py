"""IQ -> 48 kHz NFM audio -> AFSK frames for one APRS channel.

``NarrowFm`` reuses the FM app's ``Demodulator`` (software VFO mixer, decimating FIR, quadrature discriminator, audio
resampler) and only inserts one extra complex low-pass at the decimated rate, so a 12.5 kHz channel really is 12.5 kHz wide
(the stock NFM chain only removes aliases).  ``AprsChain`` adds a slow AFC and the AFSK demodulator.
"""
from __future__ import annotations

import math

import numpy as np
from scipy import signal

from ..fm.dsp import AUDIO_RATE, Demodulator, lowpass_taps
from .afsk import DEFAULT_VARIANTS, AfskDemodulator

DEFAULT_BW = 12500.0
AFC_MAX_HZ = 3500.0
AFC_GAIN = 0.12
SIGNAL_MARGIN_DB = 6.0


class NarrowFm(Demodulator):
    """NFM ``Demodulator`` with a real channel filter after the first decimation stage."""

    def __init__(self, sample_rate: float, offset_hz: float = 0.0, bandwidth_hz: float = DEFAULT_BW) -> None:
        self._ch_taps = np.ones(1)
        self._ch_zi = np.zeros(0, np.complex128)
        super().__init__(sample_rate, "nfm", offset_hz, bandwidth_hz)

    def configure(self, mode=None, bandwidth_hz=None) -> None:
        super().configure("nfm", bandwidth_hz)
        bw = self.bandwidth_hz
        self._ch_taps = lowpass_taps(self._fs1, 0.5 * bw * 0.95, 0.5 * bw * 1.35, atten=50.0)
        self._ch_zi = np.zeros(len(self._ch_taps) - 1, np.complex128)

    def process(self, iq: np.ndarray) -> np.ndarray:
        y = self._dec1.process(self._mix(iq))
        if len(y):
            y, self._ch_zi = signal.lfilter(self._ch_taps, 1.0, y, zi=self._ch_zi)
            y = y.astype(np.complex64)
            self.level_db = 10.0 * math.log10(float((y.real ** 2 + y.imag ** 2).mean()) + 1e-13)
        out = self._rs_mono.process(self._discriminator(y, self.bandwidth_hz / 2.5)) * 0.9
        return out.astype(np.float32, copy=False)


class AprsChain:
    """One channel: ``process(iq)`` returns ``(audio float32 @ 48 kHz, [decoded frames])``."""

    def __init__(self, sample_rate: float, offset_hz: float = 0.0, bandwidth_hz: float = DEFAULT_BW,
                 variants=DEFAULT_VARIANTS, afc: bool = True) -> None:
        self.nfm = NarrowFm(sample_rate, offset_hz, bandwidth_hz)
        self.afsk = AfskDemodulator(AUDIO_RATE, variants=variants)
        self.afc = afc
        self.nominal_offset = float(offset_hz)
        self.afc_hz = 0.0
        self.noise_db = None            # slow noise-floor estimate (power of the channel, dBFS)
        self.audio_db = -120.0
        self.carrier = False

    @property
    def level_db(self) -> float:
        return self.nfm.level_db

    @property
    def stats(self) -> dict:
        return self.afsk.stats

    def set_offset(self, hz: float) -> None:
        self.nominal_offset = float(hz)
        self.afc_hz = 0.0
        self.nfm.set_offset(hz)

    def set_sample_rate(self, fs: float) -> None:
        self.nfm.set_sample_rate(fs)

    def configure(self, bandwidth_hz: float) -> None:
        self.nfm.configure("nfm", bandwidth_hz)

    def process(self, iq: np.ndarray) -> tuple[np.ndarray, list[dict]]:
        audio = self.nfm.process(iq)
        if len(audio) == 0:
            return audio, []
        lvl = self.nfm.level_db
        # noise floor: follows the level down at once, creeps up slowly (0.4 dB/s at 20 blocks/s)
        self.noise_db = lvl if self.noise_db is None else min(lvl, self.noise_db + 0.02)
        self.carrier = False

    @property
    def level_db(self) -> float:
        return self.nfm.level_db

    @property
    def stats(self) -> dict:
        return self.afsk.stats

    def set_offset(self, hz: float) -> None:
        self.nominal_offset = float(hz)
        self.afc_hz = 0.0
        self.nfm.set_offset(hz)

    def set_sample_rate(self, fs: float) -> None:
        self.nfm.set_sample_rate(fs)

    def configure(self, bandwidth_hz: float) -> None:
        self.nfm.configure("nfm", bandwidth_hz)

    def process(self, iq: np.ndarray) -> tuple[np.ndarray, list[dict]]:
        audio = self.nfm.process(iq)
        if len(audio) == 0:
            return audio, []
        lvl = self.nfm.level_db
        self.noise_db = lvl if self.noise_db is None else (min(self.noise_db + 0.02, lvl) if lvl < self.noise_db
                                                           else self.noise_db + 0.003 * (lvl - self.noise_db) * 0.0 + 0.004)
        self.carrier = lvl > self.noise_db + SIGNAL_MARGIN_DB
        self.audio_db = 10.0 * math.log10(float(np.mean(audio.astype(np.float64) ** 2)) + 1e-12)
        if self.afc and self.carrier:
            dc = float(audio.mean()) / 0.9 * (self.nfm.bandwidth_hz / 2.5)       # mean discriminator output, Hz
            self.afc_hz = float(np.clip(self.afc_hz + AFC_GAIN * dc, -AFC_MAX_HZ, AFC_MAX_HZ))
            self.nfm.set_offset(self.nominal_offset + self.afc_hz)
        return audio, self.afsk.process(audio)
