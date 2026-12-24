"""One receiver for several apps, and several receivers as one.

* ``BandMapper``: streaming FFT (overlap-save) block that takes a slice of a captured band to another centre and sample rate.
* ``SharedTuner`` + ``TunerView``: the tuner owns the radio of a slot; each app gets a view that behaves like a radio of its own
  (any centre and rate).  The hardware is set to the smallest span that covers what every view needs.  A change that would leave
  another view without its signal is refused.  With a single view the samples pass through untouched.
* ``StackedDevice``: K radios tuned side by side, delivered as one wide band.
"""
from __future__ import annotations

import collections
import math
import threading
import time
from fractions import Fraction

import numpy as np
from scipy import fft as sfft

from . import rates
from .device import DeviceError, SdrDevice, TuningRefused

EDGE = 0.45                              # usable part of a captured band on each side of the centre (the rest is filter roll-off)
# rates a tuner may set by itself when several views do not fit in the rate of the first one
RATES = {"rtl": (1_024_000, 1_920_000, 2_400_000), "synthetic": (1_024_000, 1_920_000, 2_400_000),
         "hackrf": (2_400_000, 4_800_000, 8_000_000), "pluto": (2_400_000, 4_800_000), "soapy": (2_400_000, 4_800_000, 8_000_000)}
BLOCKS_PER_SEC = 20
QUEUE_S = 1.5                            # what a slow app may lag behind before it loses samples


class BandMapper:
    """``process(iq)``: samples at ``fs_in`` centred on 0 -> samples at ``fs_out`` centred on ``shift`` (Hz from the input centre).
    Only ``lo``..``hi`` (Hz from the input centre) is let through, with raised-cosine edges ``taper`` Hz wide centred on them;
    what lies outside the input band comes out as silence, never as an alias."""

    def __init__(self, fs_in: float, fs_out: float, shift: float = 0.0, lo: float | None = None, hi: float | None = None,
                 taper: float | None = None) -> None:
        r = Fraction(int(round(fs_out)), int(round(fs_in)))
        p, q = r.numerator, r.denominator
        k = 8 << max(0, math.ceil(math.log2(4096 / (8 * max(p, q)))))        # a power of two: no large primes in the FFT sizes
        self.n, self.m = q * k, p * k
        self.hop, self.out_hop = self.n * 3 // 4, self.m * 3 // 4
        df = fs_in / self.n
        t = taper or 0.04 * min(fs_in, fs_out)
        lo = max(-fs_in / 2 + t / 2, shift - fs_out / 2 + t / 2, -math.inf if lo is None else lo)
        hi = min(fs_in / 2 - t / 2, shift + fs_out / 2 - t / 2, math.inf if hi is None else hi)
        b = int(round(shift / df))
        exact = abs(shift - b * df) < 1e-6
        out = np.arange(self.m)
        out[out >= (self.m + 1) // 2] -= self.m                      # signed output bin
        inp = out + b
        f = inp * df
        up, down = np.clip((f - lo) / t + 0.5, 0, 1), np.clip((hi - f) / t + 0.5, 0, 1)
        mask = np.sin(np.pi / 2 * up) ** 2 * np.sin(np.pi / 2 * down) ** 2 * (self.m / self.n)
        mask[np.abs(inp) >= self.n / 2] = 0.0
        self._idx = np.mod(inp, self.n)
        # only the bins that let something through are copied; the rest of the output spectrum is zero
        self._mask = mask.astype(np.float32)[mask > 0]
        self._idx, self._out = self._idx[mask > 0], np.flatnonzero(mask > 0)
        self._step = -2 * math.pi * b * self.hop / self.n            # phase of the coarse shift from one block to the next
        self._w = 0.0 if exact else -2 * math.pi * (shift - b * df) / fs_out           # what is left of the shift, done in time
        self._blk = 0
        self._osc = np.exp(1j * self._w * np.arange(self.out_hop)).astype(np.complex64)
        self._osc_step = self._w * self.out_hop
        self._buf = np.zeros(self.n - self.hop, np.complex64)

    def process(self, iq: np.ndarray) -> np.ndarray:
        buf = np.concatenate((self._buf, np.asarray(iq, np.complex64)))
        nb = (len(buf) - (self.n - self.hop)) // self.hop
        if nb <= 0:
            self._buf = buf
            return np.zeros(0, np.complex64)
        seg = np.lib.stride_tricks.sliding_window_view(buf, self.n)[:: self.hop][:nb]
        spec = np.zeros((nb, self.m), np.complex64)
        spec[:, self._out] = sfft.fft(seg, axis=1)[:, self._idx] * self._mask
        e = self.m // 8                                              # the mask has zero phase: both ends of a block wrap, the middle is good
        y = sfft.ifft(spec, axis=1, overwrite_x=True)[:, e: e + self.out_hop]
        k = self._blk + np.arange(nb)
        ph = np.mod(k * self._step, 2 * np.pi) + np.mod(k * self._osc_step, 2 * np.pi)
        y *= np.exp(1j * ph).astype(np.complex64)[:, None]
        if self._w:
            y *= self._osc
        self._blk += nb
        self._buf = buf[nb * self.hop:].copy()
        return y.reshape(-1).astype(np.complex64, copy=False)


class _Queue:
    """Sample FIFO between a capture thread and one reader."""

    def __init__(self) -> None:
        self.cv = threading.Condition()
        self.parts: collections.deque[np.ndarray] = collections.deque()
        self.size, self.dropped, self.error = 0, 0, None

    def put(self, x: np.ndarray, limit: float) -> None:
        if not len(x):
            return
        with self.cv:
            self.parts.append(x)
            self.size += len(x)
            while self.size > limit and len(self.parts) > 1:
                n = len(self.parts.popleft())
                self.size -= n
                self.dropped += n
            self.cv.notify_all()

    def clear(self) -> None:
        with self.cv:
            self.parts.clear()
            self.size = 0

    def fail(self, msg: str) -> None:
        with self.cv:
            self.error = msg
            self.cv.notify_all()

    def get(self, n: int, timeout: float = 8.0) -> np.ndarray:
        out, need = [], n
        end = time.monotonic() + timeout + n / 1e6
        with self.cv:
            while need:
                if self.error is not None:
                    raise DeviceError(self.error)
                if not self.parts:
                    if not self.cv.wait(max(0.0, end - time.monotonic())):
                        raise DeviceError("no samples from the receiver")
                    continue
                x = self.parts.popleft()
                if len(x) > need:
                    self.parts.appendleft(x[need:])
                    x = x[:need]
                self.size -= len(x)
                need -= len(x)
                out.append(x)
        return out[0] if len(out) == 1 else np.concatenate(out)


def plan(kind: str, needs: list[tuple[float, float, float]], current: tuple[float, float] | None = None):
    """(centre, rate) for the views ``[(centre, rate, needed width)]`` or None if no setting covers all of them."""
    lo, hi = min(c - w / 2 for c, _, w in needs), max(c + w / 2 for c, _, w in needs)

    allowed = rates.under(RATES.get(kind, (2_400_000,)))

    def covers(c, r):
        return c - EDGE * r <= lo + 1 and hi - 1 <= c + EDGE * r
    if len(needs) == 1:
        return float(needs[0][0]), int(needs[0][1])
    if current and covers(*current):
        return current
    for c, r, _ in needs:                                            # the exact setting of one of them, if it is enough
        if covers(c, r) and r <= max(allowed):
            return float(c), int(r)
    for r in allowed:
        if hi - lo <= 2 * EDGE * r:
            return (lo + hi) / 2, r
    return None


class SharedTuner:
    def __init__(self, kind: str, make_raw) -> None:
        self.kind, self.make_raw = kind, make_raw                    # make_raw() -> unopened, guarded SdrDevice
        self.lock = threading.RLock()
        self.views: list[TunerView] = []
        self.raw: SdrDevice | None = None
        self._stop = threading.Event()
        self._skip = 0                                               # samples to drop: they belong to the tuning before a change

    def _refuse(self, view, center: float) -> TuningRefused:
        others = ", ".join(sorted({v.title for v in self.views if v is not view})) or "another application"
        return TuningRefused(f"{center / 1e6:.3f} MHz is too far from what {others} receives on this same receiver: "
                           "stop it, or give one of them another receiver")

    def attach(self, view: "TunerView") -> None:
        with self.lock:
            cur = (self.raw.center_hz, self.raw.sample_rate) if self.raw is not None else None
            p = plan(self.kind, [v.need() for v in self.views] + [view.need()], cur)
            if p is None:
                raise self._refuse(view, view.center_hz)
            if self.raw is None:
                raw = self.make_raw()
                raw.open(p[0], p[1], view.gain, view.ppm)
                self.raw, self._stop = raw, threading.Event()
                self.views.append(view)
                self._map(p)
                threading.Thread(target=self._run, args=(raw, self._stop), name="tuner", daemon=True).start()
                return
            self.views.append(view)
            try:
                self._apply(p)
            except Exception:
                self.views.remove(view)
                raise

    def detach(self, view: "TunerView") -> None:
        view.q.fail("device is closed")
        with self.lock:
            if view in self.views:
                self.views.remove(view)
            if not self.views:
                self._shut()

    def _shut(self) -> None:
        raw, self.raw = self.raw, None
        self._stop.set()
        if raw is not None:
            raw.close()                                              # with the lock held: the next open finds the radio free

    def change(self, view: "TunerView", center: float, rate: int) -> None:
        with self.lock:
            if self.raw is None or view not in self.views:
                raise DeviceError("device is closed")
            old = view.center_hz, view.sample_rate
            view.center_hz, view.sample_rate = float(center), int(rate)
            p = plan(self.kind, [v.need() for v in self.views], (self.raw.center_hz, self.raw.sample_rate))
            if p is None:
                view.center_hz, view.sample_rate = old
                raise self._refuse(view, center)
            view.q.clear()
            self._apply(p)

    def _apply(self, p: tuple[float, float]) -> None:
        raw, moved = self.raw, False
        if int(p[1]) != raw.sample_rate:
            raw.set_sample_rate(int(p[1]))
            moved = True
        if p[0] != raw.center_hz:
            raw.retune(p[0])
            moved = True
        if moved:                                                    # what is in flight still belongs to the old setting
            self._skip = getattr(raw, "retune_latency_samples", 0)
        self._map(p)

    def _map(self, p: tuple[float, float]) -> None:
        for v in self.views:
            key = (p[0], p[1], v.center_hz, v.sample_rate)
            if v._key != key:
                v._key = key
                v._mapper = None if (v.center_hz, v.sample_rate) == p else BandMapper(p[1], v.sample_rate, v.center_hz - p[0])

    def _run(self, raw: SdrDevice, stop: threading.Event) -> None:
        try:
            while not stop.is_set():
                with self.lock:
                    before = (raw.center_hz, raw.sample_rate)
                iq = raw.read(max(1024, int(before[1]) // BLOCKS_PER_SEC))
                with self.lock:
                    if stop.is_set():
                        return
                    if (raw.center_hz, raw.sample_rate) != before:
                        continue                                     # read across a change: neither one thing nor the other
                    if self._skip > 0:
                        self._skip -= len(iq)
                        continue
                    work = [(v, v._mapper, v._key) for v in self.views]
                for v, m, key in work:
                    y = iq if m is None else m.process(iq)
                    if v._key is key:                                # not retuned meanwhile
                        v.q.put(y, QUEUE_S * v.sample_rate)
        except Exception as e:
            with self.lock:
                if stop.is_set():
                    return
                for v in self.views:
                    v.q.fail(str(e) or type(e).__name__)
                self.views.clear()
                self._shut()                                         # whoever comes next opens the radio again


class TunerView(SdrDevice):
    """What an app holds instead of the radio."""

    retune_latency_samples = 0

    def __init__(self, tuner: SharedTuner, kind: str, name: str, title: str = "", need_hz: float | None = None) -> None:
        super().__init__()
        self.tuner, self.kind, self.name, self.title, self.need_hz = tuner, kind, name, title, need_hz
        self.q = _Queue()
        self._key, self._mapper = None, None

    def need(self) -> tuple[float, float, float]:
        return self.center_hz, self.sample_rate, self.need_hz or 0.8 * self.sample_rate

    def open(self, center_hz, sample_rate, gain=None, ppm=0) -> None:
        self.center_hz, self.sample_rate, self.gain, self.ppm = float(center_hz), int(sample_rate), gain, int(ppm or 0)
        self.q = _Queue()
        self.tuner.attach(self)

    def read(self, n: int) -> np.ndarray:
        return self.q.get(n)

    def retune(self, center_hz: float) -> None:
        self.tuner.change(self, center_hz, self.sample_rate)

    def set_sample_rate(self, rate: int) -> None:
        self.tuner.change(self, self.center_hz, rate)

    def _raw(self) -> SdrDevice:
        raw = self.tuner.raw
        if raw is None or self not in self.tuner.views:
            raise DeviceError("device is closed")
        return raw

    def set_gain(self, gain) -> None:                                # gain and ppm belong to the radio: they change for everybody
        self._raw().set_gain(gain)
        self.gain = gain

    def set_ppm(self, ppm: int) -> None:
        self._raw().set_ppm(ppm)
        self.ppm = int(ppm)

    def close(self) -> None:
        self.tuner.detach(self)


class StackedDevice(SdrDevice):
    """Radios tuned ``STEP`` apart and joined into one band of ``len(parts) * STEP``.  The radios have independent clocks: phase is not
    continuous across a seam (a signal on it is damaged), and their streams are kept together by dropping samples now and then."""

    kind = "stack"
    STEP = 2_000_000
    PART_RATE = 2_400_000
    TAPER = 60_000.0

    def __init__(self, parts: list[SdrDevice]) -> None:
        super().__init__()
        self.parts = parts
        self.name = " + ".join(getattr(p, "slot_id", p.name) for p in parts)
        self.sample_rate = self.STEP * len(parts)
        self._q: list[_Queue] = []
        self._stop = threading.Event()
        self._gen = 0
        self._levels: list[float | None] = []

    def _offset(self, i: int) -> float:
        return (i - (len(self.parts) - 1) / 2) * self.STEP

    def open(self, center_hz, sample_rate, gain=None, ppm=0) -> None:
        if int(sample_rate) != self.STEP * len(self.parts):
            raise DeviceError(f"{len(self.parts)} receivers give {self.STEP * len(self.parts) / 1e6:g} MS/s")
        self.center_hz, self.gain, self.ppm = float(center_hz), gain, int(ppm or 0)
        try:
            for i, p in enumerate(self.parts):
                p.open(self.center_hz + self._offset(i), self.PART_RATE, gain, self.ppm)
        except Exception:
            self.close()
            raise
        self._stop = threading.Event()
        self._q = [_Queue() for _ in self.parts]
        self._levels = [None] * len(self.parts)
        for i in range(len(self.parts)):
            threading.Thread(target=self._run, args=(i, self._stop), name=f"stack-{i}", daemon=True).start()

    def _run(self, i: int, stop: threading.Event) -> None:
        p, half = self.parts[i], self.STEP / 2
        gen, m, skip = -1, None, 0
        try:
            while not stop.is_set():
                if gen != self._gen:
                    gen = self._gen
                    m = BandMapper(self.PART_RATE, self.sample_rate, -self._offset(i), -half, half, self.TAPER)
                    skip = getattr(p, "retune_latency_samples", 0) if gen else 0
                x = p.read(self.PART_RATE // BLOCKS_PER_SEC)
                if skip > 0:
                    skip -= len(x)
                    continue
                if gen != self._gen:
                    continue
                if self._levels[i] is None:                          # noise floor of this radio, to level the steps between them
                    s = np.abs(sfft.fft(x[: len(x) // 1024 * 1024].reshape(-1, 1024) * np.hanning(1024).astype(np.float32), axis=1)) ** 2
                    self._levels[i] = float(np.median(s.mean(axis=0))) + 1e-20
                    end = time.monotonic() + 0.5
                    while self._levels[0] is None and time.monotonic() < end and not stop.is_set():
                        time.sleep(0.005)
                y = m.process(x)
                ref = self._levels[0]
                if i and ref is not None:
                    y *= np.float32(min(4.0, max(0.25, math.sqrt(ref / self._levels[i]))))
                self._q[i].put(y, QUEUE_S * self.sample_rate)
        except Exception as e:
            if not stop.is_set():
                for q in self._q:
                    q.fail(f"receiver {getattr(p, 'slot_id', i)}: {e}")

    def read(self, n: int) -> np.ndarray:
        if not self._q:
            raise DeviceError("device is closed")
        sizes = [q.size for q in self._q]
        if max(sizes) - min(sizes) > 0.5 * self.sample_rate:         # one clock is faster (or one stream stalled): catch up
            for q, s in zip(self._q, sizes):
                if s - min(sizes) > 0.25 * self.sample_rate:
                    q.get(s - min(sizes))
        out = self._q[0].get(n).copy()
        for q in self._q[1:]:
            out += q.get(n)
        return out

    def _flush(self) -> None:
        self._gen += 1
        self._levels = [None] * len(self.parts)
        for q in self._q:
            q.clear()

    def retune(self, center_hz: float) -> None:
        self.center_hz = float(center_hz)
        for i, p in enumerate(self.parts):
            p.retune(self.center_hz + self._offset(i))
        self._flush()

    def set_gain(self, gain) -> None:
        self.gain = gain
        for p in self.parts:
            p.set_gain(gain)
        self._levels = [None] * len(self.parts)

    def set_ppm(self, ppm: int) -> None:
        self.ppm = int(ppm)
        for p in self.parts:
            p.set_ppm(ppm)

    def set_sample_rate(self, rate: int) -> None:
        if int(rate) != self.sample_rate:
            raise DeviceError("the width of a combined band is the number of receivers")

    def close(self) -> None:
        self._stop.set()
        for q in self._q:
            q.fail("device is closed")
        for p in self.parts:
            try:
                p.close()
            except Exception:
                pass
