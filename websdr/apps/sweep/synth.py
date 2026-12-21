"""Demo emitters for the spectrum analyzer (all pure functions of the device sample index)."""
from __future__ import annotations

import numpy as np

BLOCK_FRAME = 4096


def _hash01(k: np.ndarray, seed: int) -> np.ndarray:
    x = (k.astype(np.int64) * 2654435761 + seed * 40503) & 0xFFFFFFFF
    x ^= x >> 15
    x = (x * 2246822519) & 0xFFFFFFFF
    x ^= x >> 13
    return (x & 0xFFFF) / 65535.0


class Emitter:
    """kind: cw | fm (tone FM) | block (noise-like digital block, ``bw`` wide) | hop (frequency hopper)."""

    def __init__(self, freq, amp, kind="cw", bw=0.0, period=0.0, duty=1.0, phase=0.0, fm_dev=3e3, fm_tone=1e3,
                 channels=None, hop_s=0.25, seed=1, name="") -> None:
        self.freq, self.amp, self.kind, self.bw = float(freq), float(amp), kind, float(bw)
        self.period, self.duty, self.phase = period, duty, phase
        self.fm_dev, self.fm_tone, self.hop_s, self.seed, self.name = fm_dev, fm_tone, hop_s, seed, name
        self.channels = list(channels or [])

    def extent(self) -> tuple[float, float]:
        if self.kind == "hop":
            return min(self.channels) - 5e3, max(self.channels) + 5e3
        return self.freq - self.bw / 2 - 5e3, self.freq + self.bw / 2 + 5e3

    def gate(self, t: np.ndarray) -> np.ndarray | float:
        if self.period <= 0 or self.duty >= 1:
            return 1.0
        ph = (t + self.phase) % self.period
        on = self.duty * self.period
        ramp = 1e-3
        return np.clip(np.minimum(ph, on - ph) / ramp + 0.5, 0.0, 1.0) * (ph < on)

    def render(self, center: float, fs: float, idx: np.ndarray) -> np.ndarray | None:
        lo, hi = self.extent()
        if hi < center - fs / 2 or lo > center + fs / 2:
            return None
        t = idx / fs
        g = self.gate(t)
        if isinstance(g, np.ndarray) and not g.any():
            return None
        if self.kind == "hop":
            slot = np.floor(t / self.hop_s).astype(np.int64)
            ch = (_hash01(slot, self.seed) * len(self.channels)).astype(int).clip(0, len(self.channels) - 1)
            y = np.zeros(len(idx), dtype=np.complex64)
            for i, f in enumerate(self.channels):
                m = ch == i
                if m.any() and abs(f - center) < fs / 2:
                    y += (m * np.exp(2j * np.pi * (np.mod((f - center) * idx, fs) / fs))).astype(np.complex64)
            return (self.amp * g * y).astype(np.complex64)
        off = self.freq - center
        carrier = 2 * np.pi * (np.mod(off * idx, fs) / fs)
        if self.kind == "block":
            base = self._block_baseband(fs, idx)
            return (self.amp * g * base * np.exp(1j * carrier)).astype(np.complex64)
        ph = carrier
        if self.kind == "fm":
            beta = self.fm_dev / self.fm_tone
            ph = carrier + beta * np.sin(2 * np.pi * self.fm_tone * t)
        return (self.amp * g * np.exp(1j * ph)).astype(np.complex64)

    def _block_baseband(self, fs: float, idx: np.ndarray) -> np.ndarray:
        """Noise-like band-limited signal made of independent random-phase frames (OFDM-ish)."""
        n = BLOCK_FRAME
        kmax = int(self.bw / 2 / fs * n)
        f0, f1 = int(idx[0] // n), int(idx[-1] // n)
        ks = np.concatenate((np.arange(0, kmax + 1), np.arange(n - kmax, n)))
        frames = {}
        for f in range(f0, f1 + 1):
            spec = np.zeros(n, dtype=np.complex64)
            ph = _hash01(f * n + ks, self.seed) * 2 * np.pi
            spec[ks] = np.exp(1j * ph)
            frames[f] = np.fft.ifft(spec) * (n / np.sqrt(len(ks)))
        out = np.empty(len(idx), dtype=np.complex64)
        fi = idx // n
        for f in range(f0, f1 + 1):
            m = fi == f
            out[m] = frames[f][idx[m] % n]
        return out


class SweepDemo:
    """A handful of emitters across the tuner range: continuous, intermittent, hopping and wideband blocks."""

    def __init__(self) -> None:
        hop_ch = [869.40e6 + i * 10e3 for i in range(8)]
        self.emitters = [
            Emitter(144.725e6, 0.010, "fm", fm_dev=3e3, fm_tone=1.2e3, name="continuous FM tone"),
            Emitter(433.920e6, 0.020, "cw", period=6.0, duty=0.25, phase=1.0, name="Keyfob 433 (25 % duty)"),
            Emitter(433.400e6, 0.006, "cw", name="Weak continuous carrier"),
            Emitter(446.0625e6, 0.015, "fm", period=8.0, duty=0.4, phase=2.0, fm_dev=2.5e3, fm_tone=900, name="PMR ch.1 (40 %)"),
            Emitter(446.100e6, 0.010, "fm", fm_dev=2.5e3, fm_tone=700, name="PMR ch.2 continuous"),
            Emitter(868.0e6, 0.012, "block", bw=150e3, period=4.0, duty=0.5, seed=7, name="868 digital block"),
            Emitter(868.300e6, 0.005, "cw", name="868 continuous carrier"),
            Emitter(869.45e6, 0.012, "hop", channels=hop_ch, hop_s=0.25, seed=3, name="Frequency hopper"),
            Emitter(935.2e6, 0.015, "block", bw=180e3, seed=11, name="GSM-like block"),
            Emitter(1090.0e6, 0.010, "cw", period=2.0, duty=0.5, phase=0.3, name="1090 keyed carrier"),
        ]

    def render(self, center: float, fs: float, idx: np.ndarray):
        out = None
        for e in self.emitters:
            y = e.render(center, fs, idx)
            if y is not None:
                out = y if out is None else out + y
        return out
