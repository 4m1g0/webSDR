"""Pure DSP for the spectrum analyzer: sweep planning, per-step spectra, stitching, noise floor, activity tracking.

Conventions: all spectra are in dBFS of a complex tone amplitude (a full-scale tone is 0 dB), bin ``g`` of a sweep is
centred on ``start_hz + g * bin_hz``.  Nothing here touches hardware or asyncio.
"""
from __future__ import annotations

import math
import time

import numpy as np

from .classify import suggest
from scipy import fft as sfft
from scipy.stats import gamma as _gamma

MAX_FFT = 1 << 16
MIN_FFT = 64
MAX_BINS = 400_000                 # a sweep never has more bins than this (bin_hz is raised automatically)
ORDERS = ("linear", "reverse", "interleave")


def effective_averages(n_samples: int, fft_size: int) -> float:
    """Equivalent number of independent averages of a 50 %-overlap Hann Welch estimate over ``n_samples``."""
    hop = fft_size // 2
    k = max(1, (n_samples - fft_size) // hop + 1)
    return k / (1.0 + 2.0 * (1 / 6) ** 2 * (k - 1) / k)


def dwell_samples(sample_rate: float, fft_size: int, dwell_ms: float, min_segments: int = 2) -> int:
    """Samples integrated per step: at least ``dwell_ms`` and at least ``min_segments`` overlapped FFT segments."""
    hop = fft_size // 2
    n = max(int(round(dwell_ms * 1e-3 * sample_rate)), fft_size + (min_segments - 1) * hop)
    return int(math.ceil(n / hop) * hop)


class SweepPlan:
    """Steps needed to cover ``[start_hz, stop_hz]`` with ``bin_hz`` resolution.

    ``fft_size`` is the smallest power of two giving bins no wider than ``bin_hz`` (so the real bin is
    ``sample_rate / fft_size``); only the central ``usable_bins`` of each step are kept (the band edges roll off in the
    tuner and the anti-alias filter).  Steps are ``hop = usable_bins - overlap_bins`` bins apart; with ``overlap_bins=0``
    the kept parts tile the range exactly (a signal at a step centre is then hidden by the DC-spike removal unless
    ``dc_cover`` is set, which overlaps the steps by half a step).  Global bin ``g`` lies at ``start_hz + g * bin_hz``.
    """

    def __init__(self, start_hz: float, stop_hz: float, bin_hz: float, sample_rate: float, usable_frac: float = 0.75,
                 overlap_bins: int = 0, order: str = "linear", max_bins: int = MAX_BINS,
                 dc_cover: bool = False) -> None:
        if not stop_hz > start_hz:
            raise ValueError("stop_hz must be greater than start_hz")
        if bin_hz <= 0 or sample_rate <= 0:
            raise ValueError("bin_hz and sample_rate must be positive")
        if not 0.3 <= usable_frac <= 0.95:
            raise ValueError("usable_frac must be 0.3..0.95")
        if order not in ORDERS:
            raise ValueError(f"order must be one of {ORDERS}")
        self.start_hz, self.stop_hz = float(start_hz), float(stop_hz)
        self.requested_bin_hz = float(bin_hz)
        self.sample_rate = float(sample_rate)
        self.order = order
        want = float(bin_hz)
        while True:
            fft_size = MIN_FFT
            while sample_rate / fft_size > want and fft_size < MAX_FFT:
                fft_size *= 2
            self.fft_size = fft_size
            self.bin_hz = sample_rate / fft_size
            span_bins = (self.stop_hz - self.start_hz) / self.bin_hz
            if span_bins + 1 <= max_bins:
                break
            want *= 2                                   # too many bins: coarser resolution
        self.nbins = int(math.ceil(span_bins - 1e-9)) + 1
        self.usable_bins = max(2, int(fft_size * usable_frac) // 2 * 2)
        if dc_cover:                      # every step centre (DC spike) falls inside a neighbour's kept bins: twice the steps
            overlap_bins = self.usable_bins // 2 + 2
        self.dc_cover = bool(dc_cover)
        self.overlap_bins = int(max(0, min(overlap_bins, self.usable_bins - 2)))
        self.hop_bins = self.usable_bins - self.overlap_bins
        self.n_steps = int(math.ceil(max(self.nbins - self.usable_bins, 0) / self.hop_bins)) + 1
        k = np.arange(self.n_steps)
        self.first_bin = (k * self.hop_bins).astype(np.int64)          # global bin of the first kept bin of step k
        self.centres = self.start_hz + (self.first_bin + self.usable_bins // 2) * self.bin_hz
        self.edge_bins = (fft_size - self.usable_bins) // 2            # discarded per side
        self.usable_span_hz = self.usable_bins * self.bin_hz
        self.step_order = self._order(order, self.n_steps)

    @staticmethod
    def _order(order: str, n: int) -> np.ndarray:
        idx = np.arange(n)
        if order == "reverse":
            return idx[::-1].copy()
        if order == "interleave":
            return np.concatenate((idx[0::2], idx[1::2]))
        return idx

    def freqs(self) -> np.ndarray:
        return self.start_hz + np.arange(self.nbins) * self.bin_hz

    def bin_of(self, freq_hz: float) -> int:
        return int(round((freq_hz - self.start_hz) / self.bin_hz))


class StepAnalyzer:
    """Averaged Hann periodogram of one step, DC spike interpolated, edges trimmed to the usable bins."""

    def __init__(self, fft_size: int, usable_bins: int, dc_bins: int = 3) -> None:
        self.fft_size, self.usable_bins = fft_size, usable_bins
        self.dc_bins = max(0, dc_bins) | 1 if dc_bins else 0
        self.window = np.hanning(fft_size + 1)[:-1].astype(np.float32)      # periodic Hann
        self.norm = float(self.window.sum()) ** 2
        self.lo = fft_size // 2 - usable_bins // 2

    def spectrum(self, iq: np.ndarray) -> np.ndarray:
        """Full fftshifted averaged power spectrum in dBFS (``fft_size`` values)."""
        n, hop = self.fft_size, self.fft_size // 2
        if len(iq) < n:
            raise ValueError("need at least fft_size samples")
        x = iq.astype(np.complex64, copy=False)
        x = x - x.mean()                                                     # receiver DC offset
        segs = np.lib.stride_tricks.sliding_window_view(x, n)[::hop]
        p = np.abs(sfft.fft(segs * self.window, axis=1, workers=1)) ** 2
        p = sfft.fftshift(p.mean(axis=0)) / self.norm
        return (10.0 * np.log10(p + 1e-20)).astype(np.float32)

    def process(self, iq: np.ndarray) -> np.ndarray:
        db = self.spectrum(iq)
        if self.dc_bins:
            c, h = self.fft_size // 2, self.dc_bins // 2
            a, b = c - h - 1, c + h + 1
            if a >= 0 and b < self.fft_size:
                db[a + 1:b] = np.linspace(db[a], db[b], b - a + 1, dtype=np.float32)[1:-1]
        return db[self.lo:self.lo + self.usable_bins].copy()


class Stitcher:
    """Assemble step spectra into one sweep line; in overlaps the bin closest to its step centre wins."""

    def __init__(self, plan: SweepPlan) -> None:
        self.plan = plan
        self._pos = np.abs(np.arange(plan.usable_bins) - (plan.usable_bins - 1) / 2.0)
        mid = plan.usable_bins // 2
        self._pos[mid - 1:mid + 2] = 1e6                      # interpolated DC bins: used only if nothing else covers them
        self.reset()

    def reset(self) -> None:
        self.db = np.full(self.plan.nbins, np.nan, dtype=np.float32)
        self._dist = np.full(self.plan.nbins, np.inf)

    def add(self, step: int, db_usable: np.ndarray) -> tuple[int, int]:
        """Store one step; returns the ``[first, last)`` global bins it wrote."""
        p = self.plan
        g0 = int(p.first_bin[step])
        n = min(p.usable_bins, p.nbins - g0)
        sl = slice(g0, g0 + n)
        better = self._pos[:n] < self._dist[sl]
        self.db[sl] = np.where(better, db_usable[:n], self.db[sl])
        self._dist[sl] = np.where(better, self._pos[:n], self._dist[sl])
        return g0, g0 + n

    def complete(self) -> bool:
        return bool(np.isfinite(self._dist).all())

    def result(self) -> np.ndarray:
        out = self.db.copy()
        bad = ~np.isfinite(out)
        if bad.any():
            ok = ~bad
            out[bad] = np.interp(np.flatnonzero(bad), np.flatnonzero(ok), out[ok]) if ok.any() else -130.0
        return out


def to_u8(db: np.ndarray) -> np.ndarray:
    """dB -> byte as in the wire format: dB = -130 + v * 0.5."""
    return np.clip((np.asarray(db) + 130.0) * 2.0, 0, 255).astype(np.uint8)


class NoiseFloor:
    """Per-bin running noise floor: a slow low-quantile tracker, bias-corrected to the mean noise level.

    The quantile ``q`` of the (gamma distributed, ``navg`` averages) bin power is followed with a sign-LMS update
    (equilibrium ``P(x > t) = 1 - q``); bins that are currently active move up only slowly so signals do not drag the
    floor up.  The first sweep is initialised from a blockwise median over frequency.
    """

    def __init__(self, nbins: int, navg: float = 2.0, q: float = 0.25, min_step_db: float = 0.15,
                 fast_sweeps: int = 12) -> None:
        self.nbins, self.q = nbins, q
        self.navg = max(1.0, float(navg))
        self.min_step, self.fast_sweeps = min_step_db, fast_sweeps
        self._ratio_q = float(_gamma.ppf(q, self.navg) / self.navg)
        self._ratio_med = float(_gamma.ppf(0.5, self.navg) / self.navg)
        self.bias_db = -10.0 * math.log10(self._ratio_q)          # tracked quantile -> mean level
        self.t: np.ndarray | None = None
        self.n = 0

    def reset(self) -> None:
        self.t, self.n = None, 0

    def _init(self, db: np.ndarray) -> None:
        nb = len(db)
        block = int(min(256, max(8, nb // 4)))
        nblk = max(1, nb // block)
        trim = db[:nblk * block].reshape(nblk, block)
        med = np.median(trim, axis=1)
        centres = (np.arange(nblk) + 0.5) * block
        base = np.interp(np.arange(nb), centres, med) if nblk > 1 else np.full(nb, med[0])
        self.t = (base + 10.0 * math.log10(self._ratio_q / self._ratio_med)).astype(np.float32)

    def update(self, db: np.ndarray, active: np.ndarray | None = None) -> None:
        if self.t is None or len(self.t) != len(db):
            self._init(db)
        self.n += 1
        step = max(self.min_step, 2.0 * 0.8 ** self.n) if self.n <= 4 * self.fast_sweeps else self.min_step
        up = db > self.t
        inc = np.where(up, step * self.q, -step * (1.0 - self.q))
        if active is not None:
            inc = np.where(active & up, inc * 0.1, inc)
        self.t = (self.t + inc).astype(np.float32)

    @property
    def floor_db(self) -> np.ndarray:
        if self.t is None:
            raise RuntimeError("no data yet")
        return self.t + np.float32(self.bias_db)


class ActivityTracker:
    """Turns sweeps into signals: groups adjacent active bins, tracks them over sweeps and keeps a heat counter."""

    def __init__(self, start_hz: float, bin_hz: float, nbins: int, threshold_db: float = 8.0, gap_bins: int = 2,
                 hold_sweeps: int = 2, forget_s: float = 900.0, max_signals: int = 500, heat_window: int = 200,
                 learn_sweeps: int = 2, strong_extra_db: float = 6.0, max_groups: int = 400) -> None:
        self.start_hz, self.bin_hz, self.nbins = float(start_hz), float(bin_hz), int(nbins)
        self.threshold_db = float(threshold_db)
        self.gap_bins, self.hold_sweeps, self.forget_s = gap_bins, hold_sweeps, forget_s
        self.max_signals, self.heat_window, self.learn_sweeps = max_signals, heat_window, learn_sweeps
        self.strong_extra_db, self.max_groups = strong_extra_db, max_groups
        self.reset()

    def reset(self) -> None:
        self.sweeps = 0
        self.heat = np.zeros(self.nbins, dtype=np.float32)
        self._sig: dict[int, dict] = {}
        self._next_id = 1
        self.active_mask = np.zeros(self.nbins, dtype=bool)

    # ---- detection
    def groups(self, db: np.ndarray, floor_db: np.ndarray) -> list[dict]:
        active = db > floor_db + self.threshold_db
        self.active_mask = active
        idx = np.flatnonzero(active)
        if idx.size == 0:
            return []
        cuts = np.flatnonzero(np.diff(idx) > self.gap_bins + 1) + 1
        starts = np.concatenate(([0], cuts))
        ends = np.concatenate((cuts, [idx.size])) - 1
        out = []
        for a, b in zip(starts, ends):
            s, e = int(idx[a]), int(idx[b])
            seg = db[s:e + 1]
            fl = floor_db[s:e + 1]
            w = np.maximum(10.0 ** (seg / 10.0) - 10.0 ** (fl / 10.0), 0.0)
            pk = int(np.argmax(seg))
            wsum = float(w.sum())
            cen = float((np.arange(s, e + 1) * w).sum() / wsum) if wsum > 0 else s + pk
            out.append({"centre_bin": cen, "lo_bin": s, "hi_bin": e, "peak_db": float(seg[pk]),
                        "snr_db": float(seg[pk] - fl[pk])})
        if len(out) > self.max_groups:
            out.sort(key=lambda g: -g["snr_db"])
            out = out[:self.max_groups]
        return out

    def update(self, db: np.ndarray, floor_db: np.ndarray, now: float | None = None) -> list[dict]:
        """Process one complete sweep; returns the signals that were confirmed for the first time (alerts)."""
        now = time.time() if now is None else now
        self.sweeps += 1
        sw = self.sweeps
        groups = self.groups(db, floor_db)
        a = 1.0 / min(sw, self.heat_window)
        self.heat += np.float32(a) * (self.active_mask.astype(np.float32) - self.heat)
        new: list[dict] = []
        sigs = self._sig
        keys = sorted(sigs, key=lambda k: sigs[k]["freq_hz"])
        freqs = np.array([sigs[k]["freq_hz"] for k in keys]) if keys else np.zeros(0)
        claimed: set[int] = set()
        for g in sorted(groups, key=lambda g: -g["snr_db"]):
            f = self.start_hz + g["centre_bin"] * self.bin_hz
            bw = (g["hi_bin"] - g["lo_bin"] + 1) * self.bin_hz
            hit = None
            if freqs.size:
                i = int(np.searchsorted(freqs, f))
                for j in (i - 1, i, i - 2, i + 1):
                    if 0 <= j < len(keys) and keys[j] not in claimed:
                        s = sigs[keys[j]]
                        if abs(s["freq_hz"] - f) <= max(2 * self.bin_hz, 0.5 * max(s["bw_hz"], bw)):
                            hit = s
                            break
            if hit is None:
                hit = {"id": self._next_id, "freq_hz": f, "bw_hz": bw, "peak_db": g["peak_db"], "max_db": g["peak_db"],
                       "snr_db": g["snr_db"], "first_seen": now, "last_seen": now, "hits": 0, "first_sweep": sw,
                       "last_sweep": -1, "confirmed": False}
                self._next_id += 1
                sigs[hit["id"]] = hit
            claimed.add(hit["id"])
            if hit["last_sweep"] == sw:
                continue
            if hit["hits"]:
                hit["freq_hz"] += 0.25 * (f - hit["freq_hz"])
                hit["bw_hz"] += 0.25 * (bw - hit["bw_hz"])
            hit.update(peak_db=g["peak_db"], snr_db=g["snr_db"], last_seen=now, last_sweep=sw)
            hit["max_db"] = max(hit["max_db"], g["peak_db"])
            hit["hits"] += 1
            if not hit["confirmed"] and (hit["hits"] >= 2 or g["snr_db"] >= self.threshold_db + self.strong_extra_db
                                         or g["hi_bin"] > g["lo_bin"]):
                hit["confirmed"] = True
                if sw > self.learn_sweeps:
                    new.append(self._export(hit, sw))
        # drop weak candidates that were not confirmed by the next sweep, and forget old signals
        for k in list(sigs):
            s = sigs[k]
            if (not s["confirmed"] and sw - s["last_sweep"] >= 1) or now - s["last_seen"] > self.forget_s:
                del sigs[k]
        if len(sigs) > self.max_signals:
            for k in sorted(sigs, key=lambda k: (sigs[k]["last_sweep"], sigs[k]["hits"]))[:len(sigs) - self.max_signals]:
                del sigs[k]
        return new

    def _export(self, s: dict, sw: int) -> dict:
        span = sw - s["first_sweep"] + 1
        duty = round(100.0 * s["hits"] / span, 1)
        return {"suggestions": suggest(s["freq_hz"], s["bw_hz"], duty), "id": s["id"], "freq_hz": round(s["freq_hz"], 1), "bw_hz": round(s["bw_hz"], 1),
                "peak_db": round(s["peak_db"], 1), "max_db": round(s["max_db"], 1), "snr_db": round(s["snr_db"], 1),
                "first_seen": s["first_seen"], "last_seen": s["last_seen"], "hits": s["hits"], "sweeps": span,
                "duty": round(100.0 * s["hits"] / span, 1), "active": sw - s["last_sweep"] < self.hold_sweeps}

    def signals(self) -> list[dict]:
        return [self._export(s, self.sweeps) for s in self._sig.values() if s["confirmed"]]

    def heat_u8(self) -> np.ndarray:
        return np.clip(np.rint(self.heat * 255.0), 0, 255).astype(np.uint8)


# ----------------------------------------------------------------------------------------------- several receivers
LIVE_MIN_OVERLAP = 4


def partition_steps(plan: SweepPlan, n: int) -> list[list[int]]:
    """Split the steps of ``plan`` into ``n`` frequency-contiguous chunks balanced by step count (sizes differ by at
    most one); inside each chunk the steps follow the plan's order (linear / reverse / interleave)."""
    n = max(1, int(n))
    base, extra = divmod(plan.n_steps, n)
    out, i = [], 0
    for j in range(n):
        m = base + (1 if j < extra else 0)
        local = SweepPlan._order(plan.order, m)
        out.append([i + int(x) for x in local])
        i += m
    return out


def choose_plan(start_hz: float, stop_hz: float, bin_hz: float, sample_rate: float, n_receivers: int,
                mode: str = "auto", order: str = "linear", dc_cover: bool = False) -> tuple[str, SweepPlan, str]:
    """Decide between a stepped sweep and the continuous "live" mode (every receiver tuned once to an adjacent
    sub-span, 100 % duty cycle).  Live needs ``n_steps <= n_receivers`` with a small overlap between neighbours
    (used to calibrate their levels).  Returns ``(kind, plan, reason)``."""
    n_rx = max(1, int(n_receivers))
    sweep = SweepPlan(start_hz, stop_hz, bin_hz, sample_rate, order=order, dc_cover=dc_cover)
    if mode == "sweep":
        return "sweep", sweep, "sweep mode forced"
    ov = max(LIVE_MIN_OVERLAP, sweep.usable_bins // 64)
    live = SweepPlan(start_hz, stop_hz, bin_hz, sample_rate, overlap_bins=ov if n_rx > 1 or sweep.n_steps > 1 else 0)
    if live.n_steps <= n_rx:
        span = live.usable_span_hz * live.n_steps
        return "live", live, f"{live.n_steps} receiver{'s' if live.n_steps > 1 else ''} · continuous mode {span / 1e6:.1f} MHz"
    if mode == "live":
        return "sweep", sweep, f"does not fit continuous mode ({live.n_steps} steps > {n_rx} receivers): sweeping"
    return "sweep", sweep, f"{sweep.n_steps} steps > {n_rx} receiver{'s' if n_rx > 1 else ''}: sweeping"


def estimate_offset_db(db: np.ndarray, ref_db: np.ndarray) -> float:
    """Level offset of a receiver against a reference looking at the same spectrum (median over bins: robust to
    signals, which both see)."""
    d = np.asarray(db, dtype=np.float64) - np.asarray(ref_db, dtype=np.float64)
    d = d[np.isfinite(d)]
    return float(np.median(d)) if d.size else 0.0


def peak_offset_hz(iq: np.ndarray, sample_rate: float, min_snr_db: float = 20.0, exclude_hz: float = 20e3):
    """Frequency (Hz, relative to the tuned centre) and SNR of the strongest narrow peak in ``iq`` (parabolic
    interpolation on a Hann periodogram), or None if there is no clear peak.  Used to compare tuner clocks."""
    n = 1 << int(math.floor(math.log2(max(len(iq), 1024))))
    n = min(n, 1 << 17)
    x = iq[:n].astype(np.complex64)
    x = x - x.mean()
    p = np.abs(sfft.fftshift(sfft.fft(x * np.hanning(n).astype(np.float32), workers=1))) ** 2
    db = 10.0 * np.log10(p + 1e-20)
    c, ex = n // 2, int(exclude_hz / (sample_rate / n))
    work = db.copy()
    work[c - ex:c + ex + 1] = -300.0
    k = int(np.argmax(work))
    if k < 1 or k >= n - 1:
        return None
    snr = float(work[k] - np.median(db))
    if snr < min_snr_db:
        return None
    a, b, g = work[k - 1], work[k], work[k + 1]
    den = a - 2 * b + g
    frac = 0.5 * (a - g) / den if den != 0 else 0.0
    return float((k - c + frac) * sample_rate / n), snr
