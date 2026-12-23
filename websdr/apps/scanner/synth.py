"""Demo signals for the scanner: keyed (push-to-talk) NFM/AM voice-like carriers on several channels.

Each station transmits ``on_s`` seconds every ``period_s`` seconds (offset ``phase_s``); every transmission carries a
different syllabic "speech" waveform (the generator of the demo FM stations).  Everything is a pure function of the
sample index (the contract of ``SyntheticDevice.extra_signals``).  ``speed`` > 1 shortens the pauses between transmissions (never below 4 s)."""
from __future__ import annotations

import threading

import numpy as np

from ...device import AUDIO_RATE, program_audio

NFM_DEV = 3000.0
SEEDS = 6


class KeyedStation:
    def __init__(self, freq_hz: float, amp: float, mode: str = "nfm", period_s: float = 15.0, on_s: float = 4.0,
                 phase_s: float = 1.0, ctcss_hz: float | None = None, seed: int = 1, name: str = "") -> None:
        self.freq, self.amp, self.mode = float(freq_hz), float(amp), mode
        self.period, self.on, self.phase, self.ctcss, self.seed, self.name = period_s, on_s, phase_s, ctcss_hz, seed, name
        self._tabs: dict[int, tuple[np.ndarray, np.ndarray]] = {}
        self._lock = threading.Lock()

    def _table(self, k: int):
        with self._lock:
            t = self._tabs.get(k)
            if t is None:
                n = int((self.on + 0.5) * AUDIO_RATE)
                a = program_audio(np.arange(n), "speech", self.seed * 7 + k)
                if self.ctcss:
                    a = a * 0.8 + 0.12 * np.sin(2 * np.pi * self.ctcss * np.arange(n) / AUDIO_RATE)
                ph = np.concatenate(([0.0], np.cumsum(2 * np.pi * NFM_DEV / AUDIO_RATE * a)))[:n]
                t = self._tabs[k] = (a.astype(np.float32), ph)
            return t

    def schedule(self, t: np.ndarray, speed: float = 1.0):
        """(transmission number, seconds since its key-up); ``speed`` shortens the silence between transmissions."""
        period = max(self.period / max(speed, 1e-3), self.on + 4.0)
        s = t - self.phase / max(speed, 1e-3)
        return np.floor(s / period).astype(np.int64), s % period

    def render(self, center: float, fs: float, idx: np.ndarray, speed: float = 1.0):
        off = self.freq - center
        if abs(off) > fs / 2 - 2000:
            return None
        t = idx / fs
        tx, ph = self.schedule(t, speed)
        on = (ph < self.on) & (tx >= 0)
        if not on.any():
            return None
        carrier = 2 * np.pi * (np.mod(off * idx, fs) / fs)
        y = np.zeros(len(idx), dtype=np.complex64)
        ramp = np.clip(np.minimum(ph, self.on - ph) / 0.004, 0.0, 1.0)
        for k in np.unique(tx[on]):
            m = on & (tx == k)
            a, p = self._table(int(k) % SEEDS)
            pos = np.clip(ph[m] * AUDIO_RATE, 0, len(a) - 1.001)
            if self.mode == "am":
                amp = 1.0 + 0.8 * np.interp(pos, np.arange(len(a)), a)
                y[m] = (self.amp * ramp[m] * amp * np.exp(1j * carrier[m])).astype(np.complex64)
            else:
                pp = np.interp(pos, np.arange(len(p)), p)
                y[m] = (self.amp * ramp[m] * np.exp(1j * (carrier[m] + pp))).astype(np.complex64)
        return y


def demo_stations(speed: float = 1.0) -> list[KeyedStation]:
    return [
        KeyedStation(446.00625e6, 0.020, "nfm", 14, 4.5, 1.0, None, 1, "PMR ch.1"),
        KeyedStation(446.03125e6, 0.012, "nfm", 17, 3.2, 6.0, None, 2, "PMR ch.3"),
        KeyedStation(446.08125e6, 0.030, "nfm", 23, 5.0, 9.0, 88.5, 3, "PMR ch.7 (CTCSS 88.5)"),
        KeyedStation(446.04375e6, 0.006, "nfm", 29, 3.0, 12.0, None, 4, "PMR ch.4 (weak)"),
        KeyedStation(121.725e6, 0.020, "am", 19, 4.0, 3.0, None, 5, "Airband 121.725"),
        KeyedStation(121.300e6, 0.008, "am", 31, 5.0, 15.0, None, 6, "Airband 121.300 (weak)"),
    ]


def install(device, speed: float = 1.0, stations=None) -> list[KeyedStation]:
    sts = stations if stations is not None else demo_stations(speed)
    for s in sts:
        device.extra_signals.append(lambda c, fs, idx, s=s: s.render(c, fs, idx, speed))
    return sts


DEMO_RANGES = [
    {"id": "demo-pmr", "label": "PMR446", "start_hz": 446006250, "stop_hz": 446093750, "step_hz": 12500, "mode": "nfm",
     "bw_hz": 12500, "enabled": True},
    {"id": "demo-air", "label": "Airband", "start_hz": 121100000, "stop_hz": 121800000, "step_hz": 25000, "mode": "am",
     "bw_hz": 10000, "enabled": True},
]
