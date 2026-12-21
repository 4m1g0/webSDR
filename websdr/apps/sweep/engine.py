"""Threaded machinery of the analyzer: per-receiver sample taps, shards (one receiver each) and the work queue that
splits a sweep between them (contiguous chunks first, work stealing when a shard is faster, revoked or lost)."""
from __future__ import annotations

import collections
import threading
import time

import numpy as np

from ...device import DeviceError
from .dsp import Stitcher, SweepPlan, partition_steps, to_u8

PARTIAL_PERIOD = 0.1


class StreamTap:
    """Drains a device continuously in its own thread so that nothing queues up in the socket, and lets the sweeper
    read from an exact absolute sample position.  `total` counts samples received so far; after a retune the
    stale samples are exactly those before ``total_at_retune + chunk + device latency``."""

    def __init__(self, dev, chunk: int = 32768, keep_s: float = 2.0) -> None:
        self.dev, self.chunk, self.keep_s = dev, chunk, keep_s
        self.total = 0
        self.error: BaseException | None = None
        self._q: collections.deque = collections.deque()     # (start_index, samples)
        self._cv = threading.Condition()
        self._stop = False
        self._max = 0
        self._t = threading.Thread(target=self._run, name="sweep-drain", daemon=True)
        self._t.start()

    def _run(self) -> None:
        try:
            while not self._stop:
                x = self.dev.read(self.chunk)
                with self._cv:
                    self._q.append((self.total, x))
                    self.total += len(x)
                    limit = self.total - max(self._max, int(self.keep_s * (self.dev.sample_rate or 2.4e6)))
                    while self._q and self._q[0][0] + len(self._q[0][1]) < limit:
                        self._q.popleft()
                    self._cv.notify_all()
        except BaseException as e:                  # closed device or rtl_tcp died
            with self._cv:
                self.error = e
                self._cv.notify_all()

    def stop(self) -> None:
        self._stop = True

    def join(self, timeout: float = 3.0) -> bool:
        self._t.join(timeout)
        return not self._t.is_alive()

    def alive(self) -> bool:
        return self._t.is_alive()

    def read_at(self, start: int, n: int, stop: threading.Event) -> np.ndarray:
        """Samples [start, start+n) of the stream (blocks until they have been received)."""
        end = start + n
        with self._cv:
            self._max = max(self._max, n + 4 * self.chunk)
            while self.total < end:
                if self.error is not None:
                    raise DeviceError(str(self.error) or type(self.error).__name__)
                if stop.is_set():
                    raise DeviceError("stopped")
                self._cv.wait(0.1)
            parts = [x[max(0, start - a):end - a] for a, x in self._q if a + len(x) > start and a < end]
        if not parts:
            raise DeviceError("sweep: samples were dropped before they could be read")
        return np.concatenate(parts) if len(parts) > 1 else parts[0]


class Shard:
    """One receiver taking part in the sweep: device, tap, calibration and per-step timing."""

    def __init__(self, slot, dev, primary: bool) -> None:
        self.slot, self.dev, self.primary = slot, dev, primary
        self.id = slot.id
        self.tap = StreamTap(dev)
        self.stop = threading.Event()
        self.applied: dict = {}              # sample_rate / gain / ppm already sent to the device
        self.error: str | None = None
        self.resume_at = 0                   # first sample position usable after a rate/gain/ppm change
        self.live_pos: int | None = None     # live mode: next sample position to read
        self.idx = 0                         # position in the current run
        self.offset_db = 0.0                 # level correction applied (manual if set, else auto)
        self.offset_auto = 0.0
        self.offset_manual: float | None = None
        self.ppm_diff: float | None = None
        self.step_ms: float | None = None    # EMA of retune + settle + dwell + analysis
        self.steps_done = 0
        self.state = "idle"
        self.live_k = -1
        self.span: tuple[float, float] | None = None     # frequency range of its (initial) chunk

    def set_offset_auto(self, v: float) -> None:
        self.offset_auto = float(v)
        self.refresh_offset()

    def refresh_offset(self) -> None:
        self.offset_db = self.offset_manual if self.offset_manual is not None else self.offset_auto

    def close(self) -> None:
        self.stop.set()
        self.tap.stop()
        try:
            self.dev.close()
        except Exception:
            pass
        self.tap.join(3.0)

    def info(self) -> dict:
        return {"slot": self.id, "name": getattr(self.dev, "name", ""), "kind": getattr(self.dev, "kind", ""),
                "index": getattr(self.slot, "index", None), "role": "primary" if self.primary else "extra",
                "state": self.state, "start_hz": self.span[0] if self.span else None,
                "stop_hz": self.span[1] if self.span else None, "offset_db": round(self.offset_db, 2),
                "offset_auto_db": round(self.offset_auto, 2), "offset_manual": self.offset_manual,
                "ppm_diff": None if self.ppm_diff is None else round(self.ppm_diff, 2),
                "step_ms": None if self.step_ms is None else round(self.step_ms, 2), "steps_done": self.steps_done,
                "error": self.error}


class SweepRun:
    """One pass over the plan shared by the shard workers: work queues, stitcher and progressive 'P' frames."""

    def __init__(self, plan: SweepPlan, shards: list[Shard], sid: int, emit) -> None:
        self.plan, self.shards, self.sid, self.emit = plan, shards, sid, emit
        self.lock = threading.Lock()
        self.abort = threading.Event()
        self.st = Stitcher(plan)
        chunks = partition_steps(plan, len(shards))
        self.q = [collections.deque(c) for c in chunks]
        self.dead = [False] * len(shards)
        self.owner = np.full(plan.n_steps, -1, dtype=np.int16)
        self.raw: dict[int, np.ndarray] = {}
        self.done = 0
        self.pend: list[tuple[int, int]] = []
        self.t_flush = time.monotonic()
        self.failed: list[Shard] = []
        for i, sh in enumerate(shards):
            sh.idx = i
            ks = chunks[i]
            if ks:
                lo, hi = min(ks), max(ks)
                a = plan.start_hz + plan.first_bin[lo] * plan.bin_hz
                b = plan.start_hz + (plan.first_bin[hi] + plan.usable_bins) * plan.bin_hz
                sh.span = (float(a), float(min(b, plan.stop_hz)))
            else:
                sh.span = None

    @property
    def progress(self) -> float:
        return self.done / max(1, self.plan.n_steps)

    def remaining(self) -> int:
        with self.lock:
            return sum(len(q) for q in self.q)

    def kill(self, shard: Shard) -> None:
        """The shard left (revoked / failed): its queued steps become stealable by everybody."""
        with self.lock:
            if shard in self.shards:
                self.dead[self.shards.index(shard)] = True

    def take(self, shard: Shard) -> int | None:
        with self.lock:
            q = self.q[shard.idx]
            if q:
                return q.popleft()
            best, bj = 0, -1
            for j, v in enumerate(self.q):
                if j != shard.idx and len(v) > best:
                    best, bj = len(v), j
            if bj < 0:
                return None
            v = self.q[bj]
            cnt = len(v) if self.dead[bj] else (len(v) + 1) // 2
            taken = [v.pop() for _ in range(cnt)]
            taken.reverse()
            q.extend(taken)
            return q.popleft()

    def give_back(self, shard: Shard, k: int) -> None:
        with self.lock:
            self.q[shard.idx].appendleft(k)
            self.dead[shard.idx] = True

    def add(self, shard: Shard, k: int, raw_db: np.ndarray) -> None:
        with self.lock:
            self.raw[k] = raw_db
            corrected = raw_db - np.float32(shard.offset_db) if shard.offset_db else raw_db
            self.pend.append(self.st.add(k, corrected))
            self.owner[k] = shard.idx
            self.done += 1
            now = time.monotonic()
            if now - self.t_flush >= PARTIAL_PERIOD and self.done < self.plan.n_steps:
                frames = self._partials()
                self.t_flush = now
                self.emit(frames)

    def _partials(self) -> list[bytes]:
        """Merge contiguous step ranges into 'P' frames (caller holds the lock)."""
        import struct
        hdr = struct.Struct("<BIddII")
        runs: list[list[int]] = []
        for a, b in sorted(self.pend):
            if runs and a <= runs[-1][1]:
                runs[-1][1] = max(runs[-1][1], b)
            else:
                runs.append([a, b])
        self.pend = []
        p = self.plan
        return [hdr.pack(ord("P"), self.sid, p.start_hz, p.bin_hz, p.nbins, a) + to_u8(self.st.db[a:b]).tobytes()
                for a, b in runs]

    def segments(self) -> list[dict]:
        """Which receiver measured which part of the range (merged runs of steps), for the UI."""
        p, out = self.plan, []
        k = 0
        while k < p.n_steps:
            o = int(self.owner[k])
            j = k
            while j + 1 < p.n_steps and int(self.owner[j + 1]) == o:
                j += 1
            a = p.start_hz + p.first_bin[k] * p.bin_hz
            b = p.start_hz + min(p.nbins, p.first_bin[j] + p.usable_bins) * p.bin_hz
            out.append({"start_hz": float(a), "stop_hz": float(b), "dev": o})
            k = j + 1
        return out
