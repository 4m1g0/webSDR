"""NOAA APT (Automatic Picture Transmission) decoder working on FM-demodulated audio.

Signal: a 2400 Hz subcarrier, amplitude-modulated with 4160 pixels/s (2 lines/s, 2080 pixels per line) on an FM carrier.
Line layout (pixels): sync A (39, seven cycles of 1040 Hz) | space A (47) | image A (909) | telemetry A (45) |
sync B (39, seven cycles of 832 Hz) | space B (47) | image B (909) | telemetry B (45).  Telemetry is a frame of 16 wedges of
8 lines (8 grey steps, a zero-modulation reference, four temperature probes, a patch temperature, a back-scan value and a
channel-identification wedge), 128 lines per frame.

Pipeline: AM envelope (analytic signal) -> low-pass + decimation to 4160 px/s -> sync-A correlation (acquisition over the
whole line, then +-8 px tracking with a small period estimate) -> line extraction with sub-pixel interpolation -> A/B split,
per-image contrast stretch (telemetry wedges 9 and 8 as black/white reference when found, percentiles otherwise), simple
false colour from the A (visible/near-IR) and B (thermal IR) channels.

Validated against the synthetic encoder in ``synth.py`` only, not against recordings.
"""
from __future__ import annotations

import numpy as np
from scipy import signal

from .events import Event

PX_RATE = 4160
LINE_PX = 2080
W_IMG = 909
SYNC_A = np.array([0] * 4 + [255, 255, 0, 0] * 7 + [0] * 7, np.float64)
OFF_A_IMG, OFF_A_TEL = 39 + 47, 39 + 47 + 909
OFF_B = 1040
OFF_B_IMG, OFF_B_TEL = OFF_B + 39 + 47, OFF_B + 39 + 47 + 909
TEL_W = 45
MIN_LINES = 24


def analytic_taps(fs: float, lo: float, hi: float) -> np.ndarray:
    nb = int(fs / 200.0) | 1
    bp = signal.firwin(nb, [lo, hi], pass_zero=False, fs=fs, window=("kaiser", 6.0))
    nh = 121
    k = np.arange(nh) - nh // 2
    with np.errstate(divide="ignore", invalid="ignore"):
        h = np.where(k % 2 != 0, 2.0 / (np.pi * k), 0.0) * np.kaiser(nh, 6.0)
    an = np.zeros(nh, np.complex128)
    an[nh // 2] = 1.0
    return np.convolve(bp, an + 1j * h)


def stretch(img: np.ndarray, lo: float | None = None, hi: float | None = None) -> np.ndarray:
    x = img.astype(np.float32)
    if lo is None or hi is None:
        lo, hi = np.percentile(x, 1.0), np.percentile(x, 99.5)
    if hi - lo < 1.0:
        hi = lo + 1.0
    return np.clip((x - lo) / (hi - lo) * 255.0, 0, 255).astype(np.uint8)


def false_colour(vis: np.ndarray, ir: np.ndarray) -> np.ndarray:
    """(H, W) uint8 visible/near-IR and thermal IR (bright = cold, as APT shows it) -> (H, W, 3) uint8.
    Simple rule-based palette: sea blue, land green/brown shaded by the visible channel, clouds white."""
    v, t = vis.astype(np.float32) / 255.0, ir.astype(np.float32) / 255.0
    cloud = np.clip((t - 0.55) / 0.25, 0, 1)
    cloud = np.maximum(cloud, np.clip((v - 0.72) / 0.2, 0, 1) * np.clip(t * 2.0, 0, 1))
    land = np.clip((v - 0.22) / 0.25, 0, 1)
    sea = np.stack((10 + 40 * v, 40 + 90 * v, 100 + 120 * v), axis=-1)
    gnd = np.stack((50 + 150 * v, 80 + 110 * v, 30 + 50 * v), axis=-1)
    base = sea * (1 - land[..., None]) + gnd * land[..., None]
    white = (150.0 + 105.0 * np.maximum(v, t))[..., None] * np.ones(3, np.float32)
    out = base * (1 - cloud[..., None]) + white * cloud[..., None]
    return np.clip(out, 0, 255).astype(np.uint8)


def telemetry(strip: np.ndarray) -> dict | None:
    """``strip``: per-line mean of the 45-px telemetry area (len >= 136).  Finds the 16-wedge frame by the 255 -> 0 step
    between wedge 8 and the zero-modulation wedge 9 and returns the wedge means averaged over all complete frames."""
    n = len(strip)
    if n < 17 * 8:
        return None
    s = strip.astype(np.float64)
    best = None
    for ph in range(8):
        nb = (n - ph) // 8
        if nb < 17:
            continue
        m = s[ph:ph + nb * 8].reshape(nb, 8).mean(axis=1)
        d = np.diff(m)
        score = -d.min() if len(d) else 0.0
        # the step from wedge 8 to wedge 9 is the largest drop; its position gives the frame phase
        if best is None or score > best[0]:
            best = (score, ph, m)
    if best is None:
        return None
    _, ph, m = best
    drops = np.flatnonzero(np.diff(m) < -0.5 * (m.max() - m.min()))
    if len(drops) == 0:
        return None
    first = int(drops[0]) + 1 - 8                    # block index of wedge 1 relative to the first drop
    while first < 0:
        first += 16
    frames = []
    j = first
    while j + 16 <= len(m):
        frames.append(m[j:j + 16])
        j += 16
    if not frames:
        return None
    w = np.mean(frames, axis=0)
    steps = w[:8]
    ok = bool(np.all(np.diff(steps) > 0) and w[8] < steps[0])
    chan = None
    if ok:
        chan = int(np.argmin(np.abs(steps[:6] - w[15]))) + 1
    return {"wedges": [round(float(x), 1) for x in w], "valid": ok, "channel": chan, "frames": len(frames),
            "black": float(w[8]), "white": float(steps[-1])}


class AptDecoder:
    """Streaming APT decoder on audio at ``fs`` (default 20800 Hz = 5 x 4160)."""

    def __init__(self, fs: float = 20800.0) -> None:
        r = fs / PX_RATE
        if abs(r - round(r)) > 1e-6 or r < 4:
            raise ValueError("APT audio rate must be an integer multiple (>= 4) of 4160 Hz")
        self.fs, self.r = float(fs), int(round(r))
        self.taps = analytic_taps(fs, 450.0, min(4300.0, fs / 2 * 0.9))
        self.zi = np.zeros(len(self.taps) - 1, np.complex128)
        self.lp = signal.firwin(101, 2150.0, fs=fs, window=("kaiser", 6.0))
        self.lp_zi = np.zeros(len(self.lp) - 1)
        self.gidx = 0                                   # global envelope sample counter (for decimation phase)
        self.px = np.zeros(0, np.float32)
        self.px_base = 0                                # absolute pixel index of px[0]
        self.locked = False
        self.next_anchor = 0.0
        self.period_err = 0.0
        self.low_q = 0
        self.lines: list[np.ndarray] = []               # raw normalised lines (2080,) of the current image
        self.quals: list[float] = []                    # sync correlation of every line
        self._gains: list = []
        self.status_text = "searching for the APT sync"
        self.last_quality = 0.0
        self._tmpl = (SYNC_A - SYNC_A.mean()) / np.linalg.norm(SYNC_A - SYNC_A.mean())

    # ----------------------------------------------------------------------------------------- front end
    def _pixels(self, audio: np.ndarray) -> np.ndarray:
        z, self.zi = signal.lfilter(self.taps, 1.0, np.asarray(audio, np.float64), zi=self.zi)
        env = np.abs(z)
        env, self.lp_zi = signal.lfilter(self.lp, 1.0, env, zi=self.lp_zi)
        idx = self.gidx + np.arange(len(env))
        self.gidx += len(env)
        return env[idx % self.r == 0].astype(np.float32)

    def feed_audio(self, audio: np.ndarray) -> list[Event]:
        ev: list[Event] = []
        self.px = np.concatenate((self.px, self._pixels(audio)))
        while True:
            if not self.locked:
                if not self._acquire(ev):
                    break
            elif not self._next_line(ev):
                break
        return ev

    # ----------------------------------------------------------------------------------------- sync
    def _corr(self, x: np.ndarray) -> np.ndarray:
        """Normalised correlation coefficient of the sync-A template with every 39-px window of ``x``."""
        n = len(self._tmpl)
        if len(x) < n:
            return np.zeros(0)
        c = signal.correlate(x, self._tmpl, mode="valid", method="fft")
        cs = np.concatenate(([0.0], np.cumsum(x, dtype=np.float64)))
        cs2 = np.concatenate(([0.0], np.cumsum(x.astype(np.float64) ** 2)))
        mean = (cs[n:] - cs[:-n]) / n
        var = (cs2[n:] - cs2[:-n]) / n - mean ** 2
        return c / (np.sqrt(np.maximum(var, 1e-12) * n))

    def _acquire(self, ev) -> bool:
        need = LINE_PX * 6 + 64
        if len(self.px) < need:
            return False
        x = self.px[:need].astype(np.float64)
        c = self._corr(x)
        m = (len(c) // LINE_PX)
        folded = np.zeros(LINE_PX)
        for k in range(m):
            folded += c[k * LINE_PX:(k + 1) * LINE_PX]
        folded /= max(1, m)
        p = int(np.argmax(folded))
        peak = float(folded[p])
        if peak >= 0.45 and peak > 2.5 * float(np.median(np.abs(folded)) + 1e-6):
            self.locked = True
            self.next_anchor = float(p + self.px_base)
            self.low_q = 0
            self.status_text = "APT locked"
            ev.append(Event("image_start", {"mode": "APT", "width": 2 * W_IMG, "height": None, "lines": 0}))
            return True
        # no sync in the first 3 s: slide on, keeping the last line
        drop = need - LINE_PX
        self.px = self.px[drop:]
        self.px_base += drop
        return True

    def _refine(self, centre: float) -> tuple[float, float]:
        """Best sync-A position near ``centre`` (+-8 px): returns (anchor, correlation)."""
        lo = int(round(centre)) - 8 - self.px_base
        hi = int(round(centre)) + 8 - self.px_base + len(self._tmpl)
        lo2 = max(0, lo)
        seg = self.px[lo2:hi].astype(np.float64)
        c = self._corr(seg)
        if len(c) == 0:
            return centre, 0.0
        k = int(np.argmax(c))
        pos = float(k)
        if 0 < k < len(c) - 1:                              # parabolic sub-pixel peak
            a, b, d = c[k - 1], c[k], c[k + 1]
            den = a - 2 * b + d
            if abs(den) > 1e-9:
                pos += 0.5 * (a - d) / den
        return lo2 + pos + self.px_base, float(c[k])

    def _next_line(self, ev) -> bool:
        a_exp = self.next_anchor
        need = int(a_exp) + LINE_PX + 24 - self.px_base
        if len(self.px) < need:
            return False
        anchor, q = self._refine(a_exp)
        self.last_quality = q
        ok = q >= 0.6
        if not ok:
            anchor = a_exp
            self.low_q += 1
        else:
            self.low_q = 0
            if self.lines:
                self.period_err = 0.9 * self.period_err + 0.1 * ((anchor - (self.prev_anchor)) - LINE_PX)
        self.prev_anchor = anchor
        if self.low_q > 20:                                   # signal lost: close the image
            self._finish(ev, complete=False, drop_tail=self.low_q - 1)
            self.locked = False
            keep = int(a_exp) - self.px_base
            self.px = self.px[max(0, keep):]
            self.px_base += max(0, keep)
            return True
        pos = anchor + np.arange(LINE_PX) - self.px_base
        i0 = np.floor(pos).astype(np.int64)
        fr = (pos - i0).astype(np.float32)
        line = self.px[i0] * (1 - fr) + self.px[i0 + 1] * fr
        # per-line amplitude reference: the mean of the sync-A burst (robust against the receiver's bandwidth, unlike its
        # peak-to-peak); absolute black/white levels come later from the telemetry wedges or percentiles
        if ok:
            self._gains.append(float(line[:39].mean()))
            self._gains = self._gains[-16:]
        ref = float(np.median(self._gains)) if self._gains else float(line[:39].mean())
        norm = line / max(ref, 1e-9) * 91.5
        self.lines.append(norm)
        self.quals.append(q if ok else 0.0)
        k = len(self.lines) - 1
        row = np.concatenate((norm[OFF_A_IMG:OFF_A_IMG + W_IMG], norm[OFF_B_IMG:OFF_B_IMG + W_IMG]))
        g8 = np.clip(row, 0, 255).astype(np.uint8)
        ev.append(Event("rows", {"y0": k, "rows": np.repeat(g8[None, :, None], 3, axis=2), "quality": round(q, 2)}))
        self.next_anchor = anchor + LINE_PX + self.period_err
        keep = int(self.next_anchor) - 64 - self.px_base
        if keep > 0:
            self.px = self.px[keep:]
            self.px_base += keep
        return True

    # ----------------------------------------------------------------------------------------- end of image
    def _finish(self, ev, complete: bool, drop_tail: int = 0) -> None:
        lines = self.lines[:len(self.lines) - drop_tail] if drop_tail else self.lines
        quals = self.quals[:len(lines)]
        while lines and quals and quals[-1] == 0.0:             # trailing lines without a sync are noise
            lines.pop()
            quals.pop()
        self.lines, self.quals = [], []
        self._gains = []
        self.status_text = "searching for the APT sync"
        if len(lines) < MIN_LINES:
            return
        L = np.array(lines, np.float32)
        a, b = L[:, OFF_A_IMG:OFF_A_IMG + W_IMG], L[:, OFF_B_IMG:OFF_B_IMG + W_IMG]
        ta = L[:, OFF_A_TEL:OFF_A_TEL + TEL_W].mean(axis=1)
        tel = telemetry(ta)
        if tel and tel["valid"] and tel["white"] - tel["black"] > 30:
            lo, hi = tel["black"], tel["white"]
            a8, b8 = stretch(a, lo, hi), stretch(b, lo, hi)
            cal = "telemetry"
        else:
            a8, b8 = stretch(a), stretch(b)
            cal = "percentile"
        both = np.concatenate((a8, b8), axis=1)
        rgb = np.repeat(both[:, :, None], 3, axis=2)
        meta = {"mode": "APT", "lines": len(lines), "calibration": cal, "telemetry": tel,
                "duration_s": round(len(lines) / 2.0, 1)}
        ev.append(Event("image", {"image": rgb, "mode": "APT", "complete": bool(complete), "meta": meta,
                                  "extra": {"A": a8, "B": b8, "colour": false_colour(a8, b8)}}))

    def finish(self) -> list[Event]:
        ev: list[Event] = []
        if self.locked:
            self._finish(ev, complete=True)
            self.locked = False
        return ev
