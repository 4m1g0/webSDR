"""Synthetic encoders used by the tests and the demo mode: an SSTV encoder, an APT encoder and a demo satellite pass.

None of this is needed to receive real signals.  The encoders follow the same published timing tables as the decoders
(``sstv.py``, ``apt.py``), so a round trip proves self-consistency and noise/offset behaviour, not agreement with a
particular real-world transmitter.
"""
from __future__ import annotations

import math

import numpy as np

from .sstv import BLACK_HZ, MODES, WHITE_HZ, Mode, rgb_to_ycc


# ------------------------------------------------------------------------------------------------ SSTV
def _fit(img: np.ndarray, h: int, w: int) -> np.ndarray:
    """Nearest-neighbour resize of an (H, W, 3) uint8 image."""
    ys = (np.arange(h) * img.shape[0] // h).clip(0, img.shape[0] - 1)
    xs = (np.arange(w) * img.shape[1] // w).clip(0, img.shape[1] - 1)
    return img[np.ix_(ys, xs)]


def _hz(v: np.ndarray) -> np.ndarray:
    return BLACK_HZ + np.asarray(v, np.float64) / 255.0 * (WHITE_HZ - BLACK_HZ)


class _Timeline:
    """Builds a per-sample frequency array from (start_ms, duration_ms, freq or per-pixel freqs) pieces."""

    def __init__(self, total_ms: float, fs: float, fill: float = BLACK_HZ) -> None:
        self.fs = fs
        self.f = np.full(int(round(total_ms * fs / 1000.0)) + 8, fill, np.float64)

    def tone(self, t_ms: float, dur_ms: float, hz: float) -> None:
        a, b = int(round(t_ms * self.fs / 1000.0)), int(round((t_ms + dur_ms) * self.fs / 1000.0))
        if a < len(self.f):
            self.f[max(a, 0):min(b, len(self.f))] = hz

    def pixels(self, t_ms: float, dur_ms: float, hz: np.ndarray) -> None:
        n = len(hz)
        edges = np.rint((t_ms + dur_ms * np.arange(n + 1) / n) * self.fs / 1000.0).astype(np.int64)
        seg = np.repeat(hz, np.diff(edges))
        a = edges[0]
        self.f[a:a + len(seg)] = seg


def vis_bits(code: int) -> list[int]:
    bits = [(code >> i) & 1 for i in range(7)]
    bits.append(sum(bits) % 2)
    return bits


def sstv_encode(img: np.ndarray, mode_name: str, fs: float = 24000.0, lead_ms: float = 200.0, tail_ms: float = 300.0,
                amplitude: float = 0.8, vis: bool = True) -> np.ndarray:
    """Audio (float32, ``fs``) of a complete SSTV transmission of ``img`` (RGB uint8, any size) in the given mode."""
    mode: Mode = MODES[mode_name]
    img = _fit(np.asarray(img, np.uint8), mode.height, mode.width)
    head_ms = lead_ms + 300 + 10 + 300 + 30 + 8 * 30 + 30
    total = head_ms + mode.first_sync_ms + mode.lines * mode.line_ms + tail_ms + 400
    tl = _Timeline(total, fs)
    tl.tone(0, head_ms, 1900.0)
    t = lead_ms
    tl.tone(t, 300, 1900.0)
    tl.tone(t + 300, 10, 1200.0)
    tl.tone(t + 310, 300, 1900.0)
    t += 610
    if vis:
        tl.tone(t, 30, 1200.0)
        for i, bit in enumerate(vis_bits(mode.vis)):
            tl.tone(t + 30 * (i + 1), 30, 1100.0 if bit else 1300.0)
        tl.tone(t + 270, 30, 1200.0)
    t0 = t + 300                                    # image start
    r, g, b = (img[..., i].astype(np.float64) for i in range(3))
    if mode.kind in ("robot36", "robot72", "pd"):
        y, cr, cb = rgb_to_ycc(img)
    for k in range(mode.lines):
        a = t0 + mode.first_sync_ms + k * mode.line_ms          # anchor: start of the sync pulse
        tl.tone(a, mode.sync_ms, 1200.0)
        if mode.kind == "rgb":
            for sc in mode.scans:
                tl.pixels(a + sc.start_ms, sc.dur_ms, _hz({"R": r, "G": g, "B": b}[sc.target][k]))
            if mode.name.startswith("Martin"):
                tl.tone(a + mode.sync_ms, 0.572, 1500.0)
        elif mode.kind == "robot36":
            tl.pixels(a + 12.0, 88.0, _hz(y[k]))
            even = k % 2 == 0
            tl.tone(a + 100.0, 4.5, 1500.0 if even else 2300.0)
            tl.tone(a + 104.5, 1.5, 1900.0)
            kk = k if even else k - 1
            c = (cr if even else cb)[kk:kk + 2].mean(axis=0)
            tl.pixels(a + 106.0, 44.0, _hz(c.reshape(-1, 2).mean(axis=1)))
        elif mode.kind == "robot72":
            tl.pixels(a + 12.0, 138.0, _hz(y[k]))
            tl.tone(a + 150.0, 4.5, 1500.0)
            tl.tone(a + 154.5, 1.5, 1900.0)
            tl.pixels(a + 156.0, 69.0, _hz(cr[k].reshape(-1, 2).mean(axis=1)))
            tl.tone(a + 225.0, 4.5, 2300.0)
            tl.tone(a + 229.5, 1.5, 1900.0)
            tl.pixels(a + 231.0, 69.0, _hz(cb[k].reshape(-1, 2).mean(axis=1)))
        else:
            tl.tone(a + 20.0, 2.08, 1500.0)
            s0 = mode.scans
            tl.pixels(a + s0[0].start_ms, s0[0].dur_ms, _hz(y[2 * k]))
            tl.pixels(a + s0[1].start_ms, s0[1].dur_ms, _hz(cr[2 * k:2 * k + 2].mean(axis=0)))
            tl.pixels(a + s0[2].start_ms, s0[2].dur_ms, _hz(cb[2 * k:2 * k + 2].mean(axis=0)))
            tl.pixels(a + s0[3].start_ms, s0[3].dur_ms, _hz(y[2 * k + 1]))
    phase = 2.0 * np.pi * np.cumsum(tl.f) / fs
    return (amplitude * np.sin(phase)).astype(np.float32)


def test_image(h: int = 240, w: int = 320) -> np.ndarray:
    """Smooth colourful test pattern (gradients and a few large blocks) that survives chroma sub-sampling."""
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    img = np.zeros((h, w, 3), np.float32)
    img[..., 0] = 40 + 200 * x / w
    img[..., 1] = 40 + 200 * y / h
    img[..., 2] = 60 + 140 * (0.5 + 0.5 * np.sin(2 * np.pi * (x / w + y / h)))
    img[h // 6: h // 2, w // 6: w // 3] = (230, 40, 40)
    img[h // 2 + 8: 5 * h // 6, w // 2: 3 * w // 4] = (40, 60, 220)
    img[h // 8: h // 3, 2 * w // 3: 7 * w // 8] = (235, 235, 235)
    return np.clip(img, 0, 255).astype(np.uint8)


# ------------------------------------------------------------------------------------------------ FM / noise helpers
def fm_modulate(audio: np.ndarray, fs_audio: float, fs_iq: float, deviation_hz: float, offset_hz: float = 0.0,
                amplitude: float = 0.5, noise: float = 0.0, seed: int = 1) -> np.ndarray:
    """Complex baseband IQ of an FM carrier at ``offset_hz`` modulated by ``audio`` (|audio| <= 1 = full deviation)."""
    from fractions import Fraction
    from scipy import signal
    fr = Fraction(int(fs_iq), int(fs_audio)).limit_denominator(1000)
    a = signal.resample_poly(audio.astype(np.float64), fr.numerator, fr.denominator)
    n = len(a)
    ph = 2.0 * np.pi * np.cumsum(deviation_hz * a / fs_iq + offset_hz / fs_iq)
    iq = amplitude * np.exp(1j * ph)
    if noise > 0:
        rng = np.random.default_rng(seed)
        iq = iq + noise * (rng.standard_normal(n) + 1j * rng.standard_normal(n)) / np.sqrt(2)
    return iq.astype(np.complex64)


def add_audio_noise(audio: np.ndarray, snr_db: float, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    p = float(np.mean(audio.astype(np.float64) ** 2))
    n = rng.standard_normal(len(audio)) * np.sqrt(p / 10 ** (snr_db / 10.0))
    return (audio + n).astype(np.float32)


# ------------------------------------------------------------------------------------------------ APT
APT_PX_RATE = 4160
APT_LINE_PX = 2080
SYNC_A = np.array([0] * 4 + [255, 255, 0, 0] * 7 + [0] * 7, np.float64)            # 39 px: 7 cycles of 1040 Hz
SYNC_B = np.array([0] * 4 + [255, 255, 255, 0, 0] * 7, np.float64)                  # 39 px: 7 cycles of 832 Hz
APT_LAYOUT = {"sync": 39, "space": 47, "image": 909, "telem": 45}


def apt_wedges(channel: int) -> np.ndarray:
    """Values (0..255) of the 16 telemetry wedges for a channel id 1..6."""
    steps = [round(255 * (i + 1) / 8) for i in range(8)]
    return np.array(steps + [0] + [128, 130, 126, 127, 125, 118] + [min(255, round(255 * channel / 8))], np.float64)


def apt_encode(img_a: np.ndarray, img_b: np.ndarray, fs: float = 20800.0, channels=(2, 4), amplitude: float = 0.6,
               lead_lines: int = 2) -> np.ndarray:
    """Audio of an APT transmission (2400 Hz AM subcarrier, ``fs`` multiple of 4160) from two (lines, 909) gray images."""
    a, b = np.asarray(img_a, np.float64), np.asarray(img_b, np.float64)
    n = min(len(a), len(b))
    lines = np.zeros((n + lead_lines, APT_LINE_PX))
    wa, wb = apt_wedges(channels[0]), apt_wedges(channels[1])
    for k in range(n + lead_lines):
        i = k - lead_lines
        w = (k // 8) % 16
        row = np.concatenate((SYNC_A, np.full(47, 0.0), a[i] if i >= 0 else np.full(909, 128.0), np.full(45, wa[w]),
                              SYNC_B, np.full(47, 255.0), b[i] if i >= 0 else np.full(909, 128.0), np.full(45, wb[w])))
        lines[k] = row
    px = lines.reshape(-1)
    r = int(round(fs / APT_PX_RATE))
    env = np.repeat(px, r)
    # smooth the pixel steps a little, as a real band-limited modulator would
    from scipy import signal
    env = signal.lfilter(*signal.butter(2, 2500.0 / (fs / 2)), env)
    t = np.arange(len(env)) / fs
    return (amplitude * (0.1 + 0.9 * np.clip(env, 0, 255) / 255.0) * np.sin(2 * np.pi * 2400.0 * t)).astype(np.float32)


def apt_test_images(lines: int = 120) -> tuple[np.ndarray, np.ndarray]:
    """Two (lines, 909) 'Earth-like' gray images: A = bright clouds on dark land/sea, B = smooth thermal gradient."""
    y, x = np.mgrid[0:lines, 0:909].astype(np.float64)
    a = 70 + 90 * (0.5 + 0.5 * np.sin(x / 60.0 + y / 25.0)) + 60 * ((x > 300) & (x < 520) & (y % 40 < 22))
    b = 40 + 180 * x / 909.0 * (0.6 + 0.4 * np.cos(y / 30.0))
    return np.clip(a, 0, 255).astype(np.uint8), np.clip(b, 0, 255).astype(np.uint8)


# ------------------------------------------------------------------------------------------------ demo satellite pass
def demo_elements(obs, t_tca: float, catnr: int, name: str, inc_deg: float = 98.7, alt_km: float = 830.0):
    """Element set of a circular orbit that passes (almost) over ``obs`` at ``t_tca`` on an ascending pass."""
    from .orbit import DEG, MU, RE, TWOPI, Elements, gmst
    inc = inc_deg * DEG
    phi = obs.lat * DEG
    s = max(-1.0, min(1.0, math.sin(phi) / math.sin(inc)))
    u = math.asin(s)                                          # argument of latitude at the pass
    ra_obs = obs.lon * DEG + gmst(t_tca)
    node = (ra_obs - math.atan2(math.cos(inc) * math.sin(u), math.cos(u))) % TWOPI
    a = RE + alt_km
    n = math.sqrt(MU / a ** 3) * 60.0                         # rad/min
    return Elements(name, catnr, t_tca, inc, node, 0.0001, 0.0, u % TWOPI, n, 0.0, source="demo")


class DemoTx:
    """One synthetic satellite transmitter as seen by the receiver: Doppler-shifted, elevation-dependent amplitude, FM
    modulated with an SSTV or APT signal that was generated ``tape`` times too fast (so a whole image fits in a short
    demo pass; the decoders are told the same factor).  A pure function of the sample index once ``tv0`` is known."""

    def __init__(self, sat, obs, clock, freq_hz: float, audio: np.ndarray, audio_rate: float, tape: int,
                 deviation_hz: float, tx_start_v: float, window: tuple[float, float]) -> None:
        from .orbit import C_KMS
        self.clock, self.freq_hz, self.tape = clock, float(freq_hz), int(tape)
        self.speed = clock.speed
        self.tx_start_v = tx_start_v
        self.rate = audio_rate * tape                          # real-time sample rate of the (fast) modulating audio
        self.ph = np.concatenate(([0.0], 2 * np.pi * deviation_hz * np.cumsum(audio.astype(np.float64)) / self.rate))
        t0, t1 = window
        self.grid = np.arange(t0, t1, 0.5)
        fd = np.empty(len(self.grid))
        amp = np.empty(len(self.grid))
        for i, t in enumerate(self.grid):
            _, el, _, rr = sat.look(obs, float(t))
            fd[i] = -freq_hz * rr / C_KMS
            amp[i] = 0.0 if el <= 0 else (0.04 + 0.42 * math.sin(math.radians(el)) ** 0.8) * min(1.0, el / 2.0)
        self.D = np.concatenate(([0.0], np.cumsum(0.5 * (fd[1:] + fd[:-1]) * 0.5)))     # integral of the shift, Hz*s(virtual)
        self.amp = amp
        self.tv0: float | None = None

    def render(self, center: float, fs: float, idx: np.ndarray):
        if idx[0] == 0 or self.tv0 is None:
            self.tv0 = self.clock.now() - float(idx[0]) / fs * self.speed
        tv = self.tv0 + idx / fs * self.speed
        if tv[-1] < self.grid[0] or tv[0] > self.grid[-1]:
            return None
        amp = np.interp(tv, self.grid, self.amp, left=0.0, right=0.0)
        if not amp.any():
            return None
        dop = np.interp(tv, self.grid[:len(self.D)], self.D) / self.speed
        k = (tv - self.tx_start_v) / self.speed * self.rate
        fm = np.interp(k, np.arange(len(self.ph)), self.ph, left=0.0, right=self.ph[-1])
        carrier = 2 * np.pi * (np.mod((self.freq_hz - center) * idx, fs) / fs)
        return (amp * np.exp(1j * (carrier + 2 * np.pi * dop + fm))).astype(np.complex64)


class SatDemo:
    """Container installed on every synthetic receiver (``SdrApp.demo_install``)."""

    def __init__(self) -> None:
        self.txs: list[DemoTx] = []

    def render(self, center: float, fs: float, idx: np.ndarray):
        out = None
        for tx in list(self.txs):
            y = tx.render(center, fs, idx)
            if y is not None:
                out = y if out is None else out + y
        return out

