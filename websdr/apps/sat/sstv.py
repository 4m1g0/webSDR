"""SSTV (slow-scan television) decoder working on FM-demodulated audio.

Supported modes: Robot 36, Robot 72, Martin M1/M2, Scottie S1/S2, PD50/PD90/PD120/PD180.

Pipeline: audio -> instantaneous frequency (analytic signal of a band-passed copy) -> VIS header detection (1900 Hz leader,
1200 Hz break, 1900 Hz leader, 1200 Hz start bit, 8 bits at 1100/1300 Hz, stop bit) -> line by line decoding: every line
is re-synchronised on its 1200 Hz sync pulse (a small phase-locked estimate of the line period follows clock errors),
pixels are the mean frequency inside each pixel window (1500 Hz = black, 2300 Hz = white).  Optionally a final linear
fit of the sync positions removes residual slant.  The timing tables follow the published mode specifications
(Barber/Dayton/Hansen); they are validated here only against the synthetic encoder in ``synth.py``, not yet against
recordings of real transmissions.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy import signal

from .events import Event

BLACK_HZ, WHITE_HZ, SYNC_HZ, LEADER_HZ = 1500.0, 2300.0, 1200.0, 1900.0
AUDIO_RATE = 24000


@dataclass(frozen=True)
class Scan:
    target: str                 # R G B (direct) | Y Cr Cb (chroma, full-range YCbCr)
    start_ms: float             # relative to the line's sync pulse start (can be negative: Scottie)
    dur_ms: float
    npix: int
    parity: int | None = None   # Robot 36: chroma present only on even (0) or odd (1) lines
    row: int = 0                # PD: which of the two rows of the line pair a Y scan belongs to


@dataclass(frozen=True)
class Mode:
    name: str
    vis: int
    width: int
    height: int
    sync_ms: float
    line_ms: float              # one line (PD: one line *pair*)
    scans: tuple
    kind: str                   # "rgb" | "robot36" | "robot72" | "pd"
    first_sync_ms: float = 0.0  # image start (end of VIS) -> first sync pulse
    rows_per_line: int = 1

    @property
    def lines(self) -> int:
        return self.height // self.rows_per_line


def _martin(name, vis, scan_ms) -> Mode:
    sep, sync = 0.572, 4.862
    g = sync + sep
    b = g + scan_ms + sep
    r = b + scan_ms + sep
    return Mode(name, vis, 320, 256, sync, r + scan_ms + sep,
                (Scan("G", g, scan_ms, 320), Scan("B", b, scan_ms, 320), Scan("R", r, scan_ms, 320)), "rgb")


def _scottie(name, vis, scan_ms) -> Mode:
    sep, sync = 1.5, 9.0
    b = -scan_ms
    g = b - sep - scan_ms
    r = sync + sep
    return Mode(name, vis, 320, 256, sync, sync + sep + 3 * scan_ms + 2 * sep,
                (Scan("G", g, scan_ms, 320), Scan("B", b, scan_ms, 320), Scan("R", r, scan_ms, 320)), "rgb",
                first_sync_ms=sep + 2 * scan_ms + sep)


def _pd(name, vis, w, h, ch_ms) -> Mode:
    s0 = 20.0 + 2.08
    return Mode(name, vis, w, h, 20.0, s0 + 4 * ch_ms,
                (Scan("Y", s0, ch_ms, w, row=0), Scan("Cr", s0 + ch_ms, ch_ms, w), Scan("Cb", s0 + 2 * ch_ms, ch_ms, w),
                 Scan("Y", s0 + 3 * ch_ms, ch_ms, w, row=1)), "pd", rows_per_line=2)


MODES: dict[str, Mode] = {m.name: m for m in (
    Mode("Robot36", 8, 320, 240, 9.0, 150.0,
         (Scan("Y", 12.0, 88.0, 320), Scan("Cr", 106.0, 44.0, 160, parity=0), Scan("Cb", 106.0, 44.0, 160, parity=1)), "robot36"),
    Mode("Robot72", 12, 320, 240, 9.0, 300.0,
         (Scan("Y", 12.0, 138.0, 320), Scan("Cr", 156.0, 69.0, 160), Scan("Cb", 231.0, 69.0, 160)), "robot72"),
    _martin("MartinM1", 44, 146.432), _martin("MartinM2", 40, 73.216),
    _scottie("ScottieS1", 60, 138.24), _scottie("ScottieS2", 56, 88.064),
    _pd("PD50", 93, 320, 256, 91.52), _pd("PD90", 99, 320, 256, 170.24),
    _pd("PD120", 95, 640, 496, 121.6), _pd("PD180", 96, 640, 496, 183.04),
)}
BY_VIS = {m.vis: m for m in MODES.values()}
ALIASES = {"robot 36": "Robot36", "robot 72": "Robot72", "martin m1": "MartinM1", "martin m2": "MartinM2",
           "scottie s1": "ScottieS1", "scottie s2": "ScottieS2"}


def find_mode(name: str | None) -> Mode | None:
    if not name or name in ("auto", "AUTO"):
        return None
    key = str(name).strip()
    if key in MODES:
        return MODES[key]
    k2 = ALIASES.get(key.lower()) or key.replace(" ", "").replace("-", "")
    for n, m in MODES.items():
        if n.lower() == k2.lower():
            return m
    raise ValueError(f"unknown SSTV mode {name!r} (known: {', '.join(MODES)})")


def ycc_to_rgb(y, cr, cb) -> np.ndarray:
    y, cr, cb = y.astype(np.float32), cr.astype(np.float32) - 128.0, cb.astype(np.float32) - 128.0
    r = y + 1.402 * cr
    g = y - 0.344136 * cb - 0.714136 * cr
    b = y + 1.772 * cb
    return np.clip(np.stack((r, g, b), axis=-1) + 0.5, 0, 255).astype(np.uint8)


def rgb_to_ycc(rgb: np.ndarray):
    r, g, b = (rgb[..., i].astype(np.float32) for i in range(3))
    y = 0.299 * r + 0.587 * g + 0.114 * b
    return y, 128.0 + (r - y) / 1.402, 128.0 + (b - y) / 1.772


# ------------------------------------------------------------------------------------------------ frequency tracker
class FreqTracker:
    """Streaming instantaneous-frequency estimator: band-pass + Hilbert in one complex FIR, then phase difference.
    The output stream is aligned with the input (the filter delay is removed by dropping the first samples)."""

    def __init__(self, fs: float, lo: float = 700.0, hi: float = 2700.0) -> None:
        self.fs = float(fs)
        nb = int(fs / 250.0) | 1
        bp = signal.firwin(nb, [lo, hi], pass_zero=False, fs=fs, window=("kaiser", 6.0))
        nh = 121
        k = np.arange(nh) - nh // 2
        with np.errstate(divide="ignore", invalid="ignore"):
            h = np.where(k % 2 != 0, 2.0 / (np.pi * k), 0.0) * np.kaiser(nh, 6.0)
        an = np.zeros(nh, np.complex128)
        an[nh // 2] = 1.0
        an = an + 1j * h
        self.taps = np.convolve(bp, an)
        self.delay = (len(self.taps) - 1) // 2
        self.zi = np.zeros(len(self.taps) - 1, np.complex128)
        self._prev = 1.0 + 0j
        self._skip = self.delay

    def process(self, x: np.ndarray) -> np.ndarray:
        if len(x) == 0:
            return np.zeros(0, np.float32)
        z, self.zi = signal.lfilter(self.taps, 1.0, np.asarray(x, np.float64), zi=self.zi)
        zz = np.concatenate(([self._prev], z))
        self._prev = z[-1]
        f = np.angle(zz[1:] * np.conj(zz[:-1])) * (self.fs / (2.0 * np.pi))
        if self._skip:
            k = min(self._skip, len(f))
            f = f[k:]
            self._skip -= k
        return f.astype(np.float32)


class _Buf:
    """Growable float buffers with cumulative sums (O(1) window means)."""

    def __init__(self) -> None:
        self.n = 0
        self.base = 0                       # absolute sample index of element 0 (after trimming)
        self.f = np.zeros(1 << 16, np.float32)
        self.cs_pix = np.zeros((1 << 16) + 1, np.float64)       # cumsum of f clipped for pixel values
        self.cs_raw = np.zeros((1 << 16) + 1, np.float64)       # cumsum of f clipped wide (VIS bits)
        self.cs_sync = np.zeros((1 << 16) + 1, np.float64)      # cumsum of the "near 1200 Hz" indicator

    @property
    def end(self) -> int:
        return self.base + self.n

    def append(self, f: np.ndarray) -> None:
        k = len(f)
        if k == 0:
            return
        if self.n + k > len(self.f):
            cap = max(len(self.f) * 2, self.n + k)
            for name, extra in (("f", 0), ("cs_pix", 1), ("cs_raw", 1), ("cs_sync", 1)):
                old = getattr(self, name)
                new = np.zeros(cap + extra, old.dtype)
                new[:len(old)] = old
                setattr(self, name, new)
        s = slice(self.n + 1, self.n + k + 1)
        self.f[self.n:self.n + k] = f
        self.cs_pix[s] = self.cs_pix[self.n] + np.cumsum(np.clip(f, 1300.0, 2500.0), dtype=np.float64)
        self.cs_raw[s] = self.cs_raw[self.n] + np.cumsum(np.clip(f, 800.0, 2800.0), dtype=np.float64)
        self.cs_sync[s] = self.cs_sync[self.n] + np.cumsum((np.abs(f - SYNC_HZ) < 160.0).astype(np.float64))
        self.n += k

    def trim(self, keep_from: int) -> None:
        """Forget samples before absolute index ``keep_from``."""
        k = keep_from - self.base
        if k <= 0 or k > self.n:
            return
        m = self.n - k
        self.f[:m] = self.f[k:self.n]
        for name in ("cs_pix", "cs_raw", "cs_sync"):
            a = getattr(self, name)
            a[:m + 1] = a[k:self.n + 1] - a[k]
        self.base += k
        self.n = m

    def mean(self, cs: np.ndarray, a, b) -> np.ndarray:
        """Mean of the series over absolute sample windows [a, b) (arrays of floats, rounded)."""
        ia = np.clip(np.rint(np.asarray(a, np.float64)).astype(np.int64) - self.base, 0, self.n)
        ib = np.clip(np.rint(np.asarray(b, np.float64)).astype(np.int64) - self.base, 0, self.n)
        ib = np.maximum(ib, ia + 1)
        ib = np.minimum(ib, self.n)
        ia = np.minimum(ia, ib - 1)
        return (cs[ib] - cs[ia]) / np.maximum(1, ib - ia)


# ------------------------------------------------------------------------------------------------ decoder
@dataclass
class _Img:
    mode: Mode
    rgb: np.ndarray
    anchors: list = field(default_factory=list)       # absolute sample index of every line's sync (found or expected)
    found: list = field(default_factory=list)         # bool: sync really detected
    cr: np.ndarray | None = None
    cb: np.ndarray | None = None
    y: np.ndarray | None = None
    line: int = 0


class SstvDecoder:
    """Streaming SSTV decoder on audio at ``fs`` (default 24 kHz).  ``feed_audio`` returns events (see decoders/base.py)."""

    def __init__(self, fs: float = AUDIO_RATE, mode: str | None = None, slant: bool = False, track: bool = True) -> None:
        self.fs = float(fs)
        self.override = find_mode(mode)
        self.slant, self.track = slant, track
        self._keep_all = bool(slant)         # the final slant fit re-reads the audio of the whole image
        self.tracker = FreqTracker(self.fs)
        self.buf = _Buf()
        self.img: _Img | None = None
        self.next_line_expected = 0.0
        self.period_err = 0.0
        self.misses = 0
        self._search_from = 0
        self.status_text = "waiting for a VIS header"
        self.last_vis: dict | None = None

    def set_mode(self, name: str | None) -> None:
        self.override = find_mode(name)

    # ---------------------------------------------------------------- helpers
    def _ms(self, ms: float) -> float:
        return ms * self.fs / 1000.0

    def feed_audio(self, audio: np.ndarray) -> list[Event]:
        events: list[Event] = []
        f = self.tracker.process(audio)
        self.buf.append(f)
        progressed = True
        while progressed:
            progressed = False
            if self.img is None:
                progressed = self._search_vis(events)
            else:
                progressed = self._decode_lines(events)
        if self.img is None:
            self.buf.trim(max(self.buf.base, self.buf.end - int(self._ms(1300))))
        return events

    def finish(self) -> list[Event]:
        events: list[Event] = []
        if self.img is not None:
            self._finish_image(events, complete=self.img.line >= self.img.mode.lines)
        return events

    # ---------------------------------------------------------------- VIS
    def _search_vis(self, events) -> bool:
        b = self.buf
        s = max(b.base, self._search_from)
        n_ms = int((b.end - s) / self._ms(1.0))
        if n_ms < 700:
            return False
        step = self._ms(1.0)
        starts = s + np.arange(n_ms) * step
        m = b.mean(b.cs_raw, starts, starts + step)
        cls = np.zeros(n_ms, np.int8)
        cls[np.abs(m - LEADER_HZ) <= 150.0] = 1
        cls[np.abs(m - SYNC_HZ) <= 150.0] = 2
        cls = signal.medfilt(cls, 5).astype(np.int8)        # noise glitches of 1-2 ms must not break a tone run
        change = np.flatnonzero(np.diff(cls)) + 1
        bounds = np.concatenate(([0], change, [n_ms]))
        runs = [(int(cls[bounds[i]]), int(bounds[i]), int(bounds[i + 1] - bounds[i])) for i in range(len(bounds) - 1)]
        # look for L(>=100) S(4..18) L(>=200) S(>=60); consecutive runs, tolerating 1-bin glitches
        i = 0
        while i + 3 < len(runs):
            c0, c1, c2, c3 = runs[i:i + 4]
            if (c0[0] == 1 and c0[2] >= 100 and c1[0] == 2 and 4 <= c1[2] <= 18 and c2[0] == 1 and c2[2] >= 200
                    and c3[0] == 2 and c3[2] >= 60):
                t_sb = s + c3[1] * step                 # start of the start bit
                need = t_sb + self._ms(300 + 20)
                if b.end < need:
                    return False                        # wait for the rest of the VIS
                code, parity_ok, bits = self._read_vis(t_sb, c0, c2, s, step)
                start = t_sb + self._ms(300)
                mode = self.override or BY_VIS.get(code)
                self._search_from = int(start)
                if mode is None:
                    events.append(Event("status", {"text": f"VIS {code} not supported" + ("" if parity_ok else " (parity error)")}))
                    self.status_text = f"unknown VIS code {code}"
                    return True
                self.last_vis = {"code": code, "parity_ok": parity_ok}
                self._start_image(mode, start, events, code, parity_ok)
                return True
            i += 1
        if len(runs) > 4:                               # keep the tail only
            self._search_from = int(s + runs[-4][1] * step)
        return False

    def _read_vis(self, t_sb: float, c0, c2, s: float, step: float):
        b = self.buf
        lead = b.mean(b.cs_raw, np.array([s + c2[1] * step + step * 10]), np.array([s + (c2[1] + c2[2]) * step - step * 10]))[0]
        corr = lead - LEADER_HZ                          # tone offset measured on the leader
        bits = []
        for k in range(8):
            a = t_sb + self._ms(30 * (k + 1) + 8)
            e = t_sb + self._ms(30 * (k + 1) + 22)
            f = float(b.mean(b.cs_raw, np.array([a]), np.array([e]))[0]) - corr
            bits.append(1 if f < SYNC_HZ else 0)
        code = sum(bit << i for i, bit in enumerate(bits[:7]))
        return code, sum(bits) % 2 == 0, bits

    # ---------------------------------------------------------------- image
    def _start_image(self, mode: Mode, start: float, events, code: int, parity_ok: bool) -> None:
        rgb = np.zeros((mode.height, mode.width, 3), np.uint8)
        rgb[:] = 24
        self.img = _Img(mode, rgb)
        if mode.kind in ("robot36", "robot72"):
            self.img.y = np.zeros((mode.height, mode.width), np.float32)
            self.img.cr = np.full((mode.height, mode.width), 128.0, np.float32)
            self.img.cb = np.full((mode.height, mode.width), 128.0, np.float32)
        self.next_line_expected = start + self._ms(mode.first_sync_ms)
        self.period_err = 0.0
        self.misses = 0
        self.status_text = f"receiving {mode.name}"
        events.append(Event("image_start", {"mode": mode.name, "width": mode.width, "height": mode.height, "vis": code,
                                            "vis_ok": parity_ok, "forced": self.override is not None}))

    def _find_sync(self, mode: Mode, expected: float, tol_ms: float):
        b = self.buf
        L = int(round(self._ms(mode.sync_ms)))
        tol = int(self._ms(tol_ms))
        lo = int(round(expected)) - tol
        hi = int(round(expected)) + tol
        if b.end < hi + L + max(2, L // 4) + 2:
            return "wait", 0.0
        G = max(2, L // 4)                  # guard after the pulse must NOT be sync (the stop bit before it may be 1200 Hz too)
        starts = np.arange(lo, hi + 1)
        ia = np.clip(starts - b.base, 0, b.n)
        ib = np.clip(starts + L - b.base, 0, b.n)
        ic = np.clip(starts + L + G - b.base, 0, b.n)
        score = (b.cs_sync[ib] - b.cs_sync[ia]) / max(1, L) - (b.cs_sync[ic] - b.cs_sync[ib]) / G
        best = float(score.max())
        if best < 0.55:
            return None, best
        cand = starts[score >= best - 0.04]
        return float(cand.mean()), best

    def _decode_lines(self, events) -> bool:
        im, b = self.img, self.buf
        mode = im.mode
        did = False
        line_s = self._ms(mode.line_ms)
        first = im.line == 0
        tol_ms = 8.0 if first else 6.0
        while im.line < mode.lines:
            exp = self.next_line_expected
            res, q = self._find_sync(mode, exp, tol_ms)
            if res == "wait":
                break
            found = res is not None
            anchor = res if found else exp
            ends = [anchor + self._ms(s.start_ms + s.dur_ms) for s in mode.scans]
            if b.end < max(ends) + 2:
                break
            starts_ms = [s.start_ms for s in mode.scans]
            if b.base > anchor + self._ms(min(starts_ms)) - 1:
                self._finish_image(events, complete=False, reason="buffer underrun")
                return True
            if found and self.track:
                if im.line > 0 and im.found and im.found[-1]:
                    err = (anchor - im.anchors[-1]) - line_s
                    self.period_err = 0.7 * self.period_err + 0.3 * err
                nxt = anchor + line_s + self.period_err
            else:
                nxt = anchor + line_s + self.period_err
            self.misses = 0 if found else self.misses + 1
            im.anchors.append(anchor)
            im.found.append(found)
            self._decode_one(im, im.line, anchor, events)
            im.line += 1
            self.next_line_expected = nxt
            did = True
            if self.misses >= 12:
                self._finish_image(events, complete=False, reason="signal lost")
                return True
            if not self._keep_all:
                b.trim(int(anchor - 2 * line_s))
        if im.line >= mode.lines:
            self._finish_image(events, complete=True)
            return True
        return did

    # ------------------------------------------------------- one line
    def _scan_values(self, anchor: float, scan: Scan, mode: Mode, buf: _Buf | None = None, raw=None) -> np.ndarray:
        b = buf or self.buf
        t0 = anchor + self._ms(scan.start_ms)
        dur = self._ms(scan.dur_ms)
        edges = t0 + dur * np.arange(scan.npix + 1) / scan.npix
        # use the central 80 % of every pixel window (less smearing from the filter transitions)
        w = np.diff(edges)
        a = edges[:-1] + 0.1 * w
        e = edges[1:] - 0.1 * w
        fm = b.mean(b.cs_pix, a, e)
        return np.clip((fm - BLACK_HZ) / (WHITE_HZ - BLACK_HZ) * 255.0, 0, 255).astype(np.float32)

    @staticmethod
    def _up(v: np.ndarray, w: int) -> np.ndarray:
        return v if len(v) == w else np.repeat(v, w // len(v))

    def _decode_one(self, im: _Img, k: int, anchor: float, events, redraw: bool = False) -> None:
        mode, W = im.mode, im.mode.width
        vals = {}
        if mode.kind == "rgb":
            for s in mode.scans:
                vals[s.target] = self._scan_values(anchor, s, mode)
            im.rgb[k] = np.stack((vals["R"], vals["G"], vals["B"]), axis=-1).astype(np.uint8)
            self._emit_rows(events, k, im.rgb[k:k + 1])
        elif mode.kind in ("robot36", "robot72"):
            y = self._scan_values(anchor, mode.scans[0], mode)
            im.y[k] = y
            if mode.kind == "robot72":
                im.cr[k] = self._up(self._scan_values(anchor, mode.scans[1], mode), W)
                im.cb[k] = self._up(self._scan_values(anchor, mode.scans[2], mode), W)
                im.rgb[k] = ycc_to_rgb(im.y[k], im.cr[k], im.cb[k])
                self._emit_rows(events, k, im.rgb[k:k + 1])
            else:
                if k % 2 == 0:
                    sc = mode.scans[1]
                    im.cr[k] = im.cr[k + 1 if k + 1 < mode.height else k] = self._up(self._scan_values(anchor, sc, mode), W)
                    im.cb[k] = im.cb[k - 1] if k > 0 else 128.0
                    im.rgb[k] = ycc_to_rgb(im.y[k], im.cr[k], im.cb[k])
                    self._emit_rows(events, k, im.rgb[k:k + 1])
                else:
                    cb = self._up(self._scan_values(anchor, mode.scans[2], mode), W)
                    im.cb[k] = im.cb[k - 1] = cb
                    for r in (k - 1, k):
                        im.rgb[r] = ycc_to_rgb(im.y[r], im.cr[r], im.cb[r])
                    self._emit_rows(events, k - 1, im.rgb[k - 1:k + 1])
        else:   # PD: two rows per line pair
            y0 = self._scan_values(anchor, mode.scans[0], mode)
            cr = self._scan_values(anchor, mode.scans[1], mode)
            cb = self._scan_values(anchor, mode.scans[2], mode)
            y1 = self._scan_values(anchor, mode.scans[3], mode)
            r0 = 2 * k
            im.rgb[r0] = ycc_to_rgb(y0, cr, cb)
            im.rgb[r0 + 1] = ycc_to_rgb(y1, cr, cb)
            self._emit_rows(events, r0, im.rgb[r0:r0 + 2])

    def _emit_rows(self, events, y0: int, rows: np.ndarray) -> None:
        events.append(Event("rows", {"y0": int(y0), "rows": rows.copy()}))

    # ------------------------------------------------------- end of image
    def _finish_image(self, events, complete: bool, reason: str | None = None) -> None:
        im = self.img
        if im is None:
            return
        self.img = None
        mode = im.mode
        rgb = im.rgb
        slant_info = None
        if self.slant and self._keep_all:
            slant_info = self._refit(im)
            if slant_info is not None:
                rgb = slant_info.pop("rgb")
        lines = im.line * mode.rows_per_line
        meta = {"mode": mode.name, "width": mode.width, "height": mode.height, "lines_decoded": lines,
                "sync_found": int(sum(im.found)), "sync_missed": int(len(im.found) - sum(im.found)),
                "period_error_samples": round(float(self.period_err), 3)}
        if slant_info:
            meta["slant"] = slant_info
        if reason:
            meta["ended"] = reason
        if not complete and lines < mode.height:
            rgb = rgb[:max(lines, 1)]
        events.append(Event("image", {"image": rgb.copy(), "mode": mode.name, "complete": bool(complete), "meta": meta}))
        self.status_text = "waiting for a VIS header"
        self._search_from = self.buf.end
        self.period_err = 0.0

    def _refit(self, im: _Img):
        mode = im.mode
        idx = np.array([i for i, f in enumerate(im.found) if f])
        if len(idx) < 8:
            return None
        pos = np.array(im.anchors)[idx]
        a, c = np.polyfit(idx, pos, 1)
        resid = pos - (a * idx + c)
        ok = np.abs(resid) < 4 * max(1.0, float(np.median(np.abs(resid))) * 1.4826)
        if ok.sum() >= 8:
            a, c = np.polyfit(idx[ok], pos[ok], 1)
        rgb = im.rgb.copy()
        ev: list = []
        sub = _Img(mode, rgb)
        sub.y, sub.cr, sub.cb = im.y, im.cr, im.cb
        for k in range(len(im.anchors)):
            self._decode_one(sub, k, a * k + c, ev)
        return {"rgb": rgb, "line_period_ms": round(a / self.fs * 1000.0, 4), "nominal_ms": mode.line_ms}
