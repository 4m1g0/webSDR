"""Per-channel audio timeline: a list of talk-spurt segments on the server wall-clock scale."""
from __future__ import annotations

import bisect
import threading

import numpy as np

SAMPLE_RATE = 8000


class Segment:
    """One talk-spurt. Audio lives in a growing int16 buffer (capacity doubling)."""

    __slots__ = ("sid", "start", "buf", "n", "virtual", "ok", "final", "call")

    def __init__(self, sid: str, start: float, call: dict | None):
        self.sid = sid
        self.start = float(start)
        self.buf = np.zeros(SAMPLE_RATE * 8, dtype=np.int16)
        self.n = 0                 # samples stored
        self.virtual = 0.0         # duration of an undecodable segment
        self.ok = True
        self.final = False
        self.call = dict(call) if call else {}

    @property
    def end(self) -> float:
        return self.start + (self.n / SAMPLE_RATE if self.ok else self.virtual)

    @property
    def audible(self) -> bool:
        return self.ok and self.n > 0

    def append(self, pcm: np.ndarray) -> None:
        k = len(pcm)
        if self.n + k > len(self.buf):
            cap = len(self.buf)
            while cap < self.n + k:
                cap *= 2
            nb = np.zeros(cap, dtype=np.int16)
            nb[: self.n] = self.buf[: self.n]
            self.buf = nb
        self.buf[self.n:self.n + k] = pcm
        self.n += k


class ChannelBuffer:
    def __init__(self, retention: float = 1800.0):
        self.retention = retention
        self._lock = threading.RLock()
        self._segs: list[Segment] = []       # ordered by start
        self._by_sid: dict[str, Segment] = {}

    # ---- producer ------------------------------------------------------------------------------
    def publish(self, sid: str, start: float, pcm: np.ndarray | None, *, duration: float | None = None,
                ok: bool = True, final: bool = False, call: dict | None = None) -> None:
        with self._lock:
            seg = self._by_sid.get(sid)
            if seg is None:
                seg = Segment(sid, start, call)
                self._by_sid[sid] = seg
                bisect.insort(self._segs, seg, key=lambda s: s.start)
            elif call is not None:
                seg.call = dict(call)
            if not ok:
                seg.ok = False
                if duration is not None:
                    seg.virtual = float(duration)
            elif pcm is not None and len(pcm):
                seg.append(np.asarray(pcm, dtype=np.int16))
            if final:
                seg.final = True

    def prune(self, now: float) -> None:
        with self._lock:
            limit = now - self.retention
            keep = [s for s in self._segs if s.end >= limit]
            if len(keep) != len(self._segs):
                self._segs = keep
                self._by_sid = {s.sid: s for s in keep}

    # ---- consumer ------------------------------------------------------------------------------
    def read(self, cursor: float, max_seconds: float) -> tuple[np.ndarray | None, float]:
        max_samples = max(1, int(round(max_seconds * SAMPLE_RATE)))
        with self._lock:
            for s in self._segs:
                if not s.audible:
                    continue
                if s.start > cursor:
                    cur = s.start            # silence between segments is skipped
                elif s.end <= cursor:
                    continue
                else:
                    cur = cursor
                off = int(round((cur - s.start) * SAMPLE_RATE))
                if off >= s.n:
                    continue                 # nothing (yet) at/after the cursor in this segment
                take = min(max_samples, s.n - off)
                pcm = s.buf[off:off + take].copy()
                return pcm, s.start + (off + take) / SAMPLE_RATE
            return None, cursor

    def live_end(self) -> float:
        with self._lock:
            ends = [s.end for s in self._segs if s.audible]
            return max(ends) if ends else 0.0

    def unheard(self, cursor: float) -> float:
        with self._lock:
            return sum(max(0.0, s.end - max(cursor, s.start)) for s in self._segs if s.audible)

    def first_unheard_start(self, cursor: float) -> float | None:
        with self._lock:
            best = None
            for s in self._segs:
                if s.audible and s.end - max(cursor, s.start) > 1e-6:
                    t = max(cursor, s.start)
                    best = t if best is None else min(best, t)
            return best

    def timeline(self, since: float) -> list[dict]:
        with self._lock:
            return [{"sid": s.sid, "start": s.start, "end": s.end, "ok": s.ok, "final": s.final,
                     "talker": s.call.get("talker"), "group": s.call.get("group"),
                     "encrypted": bool(s.call.get("encrypted"))}
                    for s in self._segs if s.end > since]

    def segment_audio(self, start: float, end: float) -> np.ndarray:
        """Concatenated audible audio inside [start, end] (silences removed); used for WAV export."""
        parts = []
        cur = start
        while cur < end:
            pcm, nxt = self.read(cur, min(5.0, end - cur))
            if pcm is None:
                break
            parts.append(pcm)
            cur = nxt
        return np.concatenate(parts) if parts else np.zeros(0, dtype=np.int16)
