"""Bell 202 AFSK (1200 baud, 1200 Hz mark / 2200 Hz space) modulator and a multi-variant streaming demodulator.

Demodulator (``AfskDemodulator``), per input chunk of audio at ``fs`` (usually 48 kHz):

1. band-pass pre-filter (FIR), shared by all variants;
2. two *correlators* (mark and space): the audio is mixed with each tone and integrated over one bit time (moving average);
3. per variant, the soft symbol ``s = |M| - k * |S|`` (``k`` = relative space gain, which compensates pre/de-emphasis of the
   radio, like Dire Wolf's parallel decoders; one variant also uses a shorter integration window);
4. clock recovery: a digital PLL that only looks at the zero crossings of ``s`` (event driven, so it costs a few
   microseconds per crossing, not per sample) and samples the symbol in the middle of the bit;
5. NRZI decoding, HDLC flag / bit-unstuffing / FCS check (``ax25.HdlcDecoder``).

A frame received by several variants is reported once (duplicates within ``DEDUP_S`` seconds of audio time are dropped).
Every stage is stateful across calls, so any chunking of the audio gives the same frames.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import signal

from .ax25 import HdlcDecoder

MARK_HZ = 1200.0
SPACE_HZ = 2200.0
BAUD = 1200.0
DEDUP_S = 1.0
PLL_GAIN = 0.30


# ------------------------------------------------------------------ modulator

def nrzi_tones(bits, start_mark: bool = True) -> np.ndarray:
    """NRZI: a 0 toggles the tone, a 1 keeps it. Returns a bool array (True = mark) per bit."""
    b = np.asarray(bits, dtype=np.uint8)
    toggles = np.cumsum(b == 0)
    return ((toggles % 2) == 0) == start_mark


def afsk_modulate(bits, fs: float = 48000.0, baud: float = BAUD, mark: float = MARK_HZ, space: float = SPACE_HZ,
                  amp: float = 0.5, baud_ppm: float = 0.0, lead_s: float = 0.0, tail_s: float = 0.0) -> np.ndarray:
    """Continuous-phase AFSK audio (float32) for ``bits`` (HDLC bits before NRZI).

    ``baud_ppm`` makes the transmitter clock run fast/slow (clock drift tests); ``lead_s`` / ``tail_s`` add silence.
    """
    tone = nrzi_tones(bits)
    spb = fs / (baud * (1.0 + baud_ppm * 1e-6))
    n = int(round(len(tone) * spb))
    idx = np.minimum((np.arange(n) / spb).astype(np.int64), len(tone) - 1)
    f = np.where(tone[idx], mark, space)
    ph = np.cumsum(2.0 * np.pi * f / fs)
    out = (amp * np.sin(ph)).astype(np.float32)
    if lead_s or tail_s:
        out = np.concatenate((np.zeros(int(lead_s * fs), np.float32), out, np.zeros(int(tail_s * fs), np.float32)))
    return out


# ------------------------------------------------------------------ demodulator

@dataclass(frozen=True)
class Variant:
    name: str
    space_gain: float = 1.0
    window: float = 1.0          # integration time in bit periods


DEFAULT_VARIANTS = (Variant("A", 1.0, 1.0), Variant("B", 0.6, 1.0), Variant("C", 1.7, 1.0), Variant("D", 1.0, 0.7))


class _Clock:
    """Event-driven bit clock recovery + NRZI decoding for one variant."""

    def __init__(self, fs: float, baud: float) -> None:
        self.step = baud / fs
        self.n0 = 0                    # global index of the next input sample
        self.t_last = -1.0             # time (in samples) up to which symbols were emitted
        self.p = 0.0                   # bit phase at t_last, [0,1): 0 = (shifted) bit boundary, 0.5 = sample instant
        self.prev_s = 0.0
        self.prev_sym = True

    def run(self, s: np.ndarray) -> np.ndarray:
        L = len(s)
        if L == 0:
            return np.zeros(0, np.uint8)
        n0, step = self.n0, self.step
        ext = np.concatenate(((self.prev_s,), s))
        sg = ext >= 0.0
        cross = np.nonzero(sg[1:] != sg[:-1])[0]
        if len(cross):
            a, b = ext[cross], ext[cross + 1]
            tcs = ((n0 - 1) + cross + a / (a - b)).tolist()
        else:
            tcs = []
        t_last, p = self.t_last, self.p
        parts: list = []
        floor = math.floor
        for t in tcs:
            dt = t - t_last
            if dt < 0.0:
                dt = 0.0
                t = t_last
            pe = p + dt * step
            m0 = floor(p - 0.5) + 1
            m1 = floor(pe - 0.5)
            if m1 >= m0:
                parts.append(t_last + (0.5 + np.arange(m0, m1 + 1) - p) / step)
            pe -= PLL_GAIN * (pe - round(pe))
            p = pe - floor(pe)
            t_last = t
        t_end = n0 + L - 1.0
        dt = t_end - t_last
        if dt > 0.0:
            pe = p + dt * step
            m0 = floor(p - 0.5) + 1
            m1 = floor(pe - 0.5)
            if m1 >= m0:
                parts.append(t_last + (0.5 + np.arange(m0, m1 + 1) - p) / step)
            p = pe - floor(pe)
            t_last = t_end
        self.t_last, self.p, self.n0, self.prev_s = t_last, p, n0 + L, float(s[-1])
        if not parts:
            return np.zeros(0, np.uint8)
        times = np.concatenate(parts)
        j = np.clip(np.rint(times).astype(np.int64) - (n0 - 1), 0, L)
        syms = np.concatenate(((self.prev_sym,), ext[j] >= 0.0))
        self.prev_sym = bool(syms[-1])
        return (syms[1:] == syms[:-1]).astype(np.uint8)


class AfskDemodulator:
    """Streaming AFSK 1200 demodulator with parallel variants. ``process(audio)`` -> list of decoded frames.

    Each result is ``{"frame": bytes (AX.25 without FCS), "variant": name, "t": audio time of the frame end, s}``.
    ``stats`` holds per-variant decode counts and the number of FCS failures.
    """

    def __init__(self, fs: float = 48000.0, baud: float = BAUD, variants=DEFAULT_VARIANTS,
                 mark: float = MARK_HZ, space: float = SPACE_HZ) -> None:
        if fs < 8.0 * baud:
            raise ValueError("sample rate too low")
        self.fs, self.baud, self.mark, self.space = float(fs), float(baud), float(mark), float(space)
        self.variants = tuple(variants)
        taps = signal.firwin(301, [800.0, 2700.0], pass_zero=False, fs=self.fs)
        self._pre = taps
        self._pre_zi = signal.lfilter_zi(taps, 1.0) * 0.0
        self._n = 0
        self._wins = sorted({max(2, int(round(self.fs / self.baud * v.window))) for v in self.variants})
        self._win_taps = {w: np.ones(w) / w for w in self._wins}
        self._win_zi = {(w, tone): np.zeros(w - 1, np.complex128) for w in self._wins for tone in "ms"}
        self._clk = {v.name: _Clock(self.fs, self.baud) for v in self.variants}
        self._hdlc = {v.name: HdlcDecoder() for v in self.variants}
        self._recent: dict[bytes, float] = {}
        self.stats = {"decoded": 0, "bad_fcs": 0, "by_variant": {v.name: 0 for v in self.variants}}

    def reset(self) -> None:
        self.__init__(self.fs, self.baud, self.variants, self.mark, self.space)

    def _mixer(self, f: float, n: int) -> np.ndarray:
        k = np.arange(self._n, self._n + n, dtype=np.float64)
        return np.exp(-2j * np.pi * (np.mod(f * k, self.fs) / self.fs))

    def process(self, audio: np.ndarray) -> list[dict]:
        x = np.asarray(audio, dtype=np.float64)
        n = len(x)
        if n == 0:
            return []
        x, self._pre_zi = signal.lfilter(self._pre, 1.0, x, zi=self._pre_zi)
        rm, rs = self._mixer(self.mark, n), self._mixer(self.space, n)
        self._n += n
        mag = {}
        for w in self._wins:
            m, self._win_zi[(w, "m")] = signal.lfilter(self._win_taps[w], 1.0, x * rm, zi=self._win_zi[(w, "m")])
            s_, self._win_zi[(w, "s")] = signal.lfilter(self._win_taps[w], 1.0, x * rs, zi=self._win_zi[(w, "s")])
            mag[w] = (np.abs(m), np.abs(s_))
        t_end = self._n / self.fs
        out: list[dict] = []
        for v in self.variants:
            w = max(2, int(round(self.fs / self.baud * v.window)))
            mm, ss = mag[w]
            bits = self._clk[v.name].run(mm - v.space_gain * ss)
            if len(bits) == 0:
                continue
            hd = self._hdlc[v.name]
            bad0 = hd.bad_fcs
            for fr in hd.feed(bits.tolist()):
                self.stats["by_variant"][v.name] += 1
                if self._dup(fr, t_end):
                    continue
                self.stats["decoded"] += 1
                out.append({"frame": fr, "variant": v.name, "t": t_end})
            if v is self.variants[0]:
                self.stats["bad_fcs"] += hd.bad_fcs - bad0
        if len(self._recent) > 64:
            self._recent = {k: t for k, t in self._recent.items() if t_end - t < DEDUP_S}
        return out

    def _dup(self, fr: bytes, t: float) -> bool:
        last = self._recent.get(fr)
        self._recent[fr] = t
        return last is not None and t - last < DEDUP_S
