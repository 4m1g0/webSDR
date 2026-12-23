"""Keeps an application listening between two calls: to the application it is one more viewer, without a browser."""
from __future__ import annotations

import asyncio
import collections
import json
import struct
import sys
import time

import numpy as np

from ..apps.decoder import DecoderClient

LOG = 2000                      # decoder messages kept
_S = struct.Struct("<BdfH")     # header of the spectrum frames of the applications


class _Socket:
    """What an application expects of the WebSocket of a viewer."""
    closed = False

    async def close(self, *_a, **_k) -> None:
        self.closed = True


def _client(app):
    kind = getattr(sys.modules[type(app).__module__], "Client", None) or DecoderClient
    return kind(_Socket())


def spectrum_db(frame: bytes) -> tuple[float, float, np.ndarray]:
    """(centre, sample rate, dB) of an 'S' frame."""
    _, center, fs, n = _S.unpack_from(frame)
    return center, fs, np.frombuffer(frame, np.uint8, n, _S.size) * 0.5 - 130.0


class Hold:
    def __init__(self, app, started: bool, on_end) -> None:
        self.app, self.started, self.on_end = app, started, on_end
        self.client = _client(app)
        self.minutes = 15.0
        self.used = time.monotonic()
        self.busy = 0                                          # calls waiting on it right now
        self.cursor = 0                                        # position when the last listen call returned
        self.log: collections.deque = collections.deque(maxlen=LOG)
        self.latest: dict[str, dict] = {}                      # last message of each kind
        self.keep: tuple[str, ...] = ()                        # message kinds that go to the log
        self.seq = 0
        self.ended: str | None = None
        self.lines: collections.deque | None = None            # raw frames for whoever is measuring the spectrum
        self.peak: tuple | None = None                         # (centre, rate, strongest level of each bin, average)
        app.clients.add(self.client)
        app._cancel_idle()
        self.task = asyncio.ensure_future(self._pump())

    def touch(self) -> None:
        self.used = time.monotonic()

    @property
    def left_s(self) -> float:
        return max(0.0, self.minutes * 60.0 - (time.monotonic() - self.used))

    async def _pump(self) -> None:
        c = self.client
        texts = next(getattr(c, n) for n in ("ctl", "q", "out") if hasattr(c, n))
        while True:
            try:
                await asyncio.wait_for(c.wake.wait(), 1.0)
            except asyncio.TimeoutError:
                pass
            c.wake.clear()
            while texts:
                self._message(texts.popleft())
            self._frames(c)
            if c.ws.closed or (self.left_s <= 0 and not self.busy):
                why = "the server is stopping" if c.ws.closed else "nobody asked for it any more"
                asyncio.ensure_future(self.end(why))
                return

    def _message(self, txt: str) -> None:
        if txt.startswith('{"type": "state"'):                 # several per second, and the application has it anyway
            return
        m = json.loads(txt)
        kind = m.get("type")
        self.latest[kind] = m
        if kind in self.keep:
            self.seq += 1
            self.log.append({**m, "id": self.seq, "t": m.get("t") or time.time()})

    def _frames(self, c) -> None:
        spec = getattr(c, "spec", None)
        if spec is not None:
            c.spec = None
            if len(spec) > _S.size and spec[0] == ord("S") and getattr(self.app, "id", "").split("-")[0] != "aprs":     # there it is audio
                center, fs, db = spectrum_db(spec)
                p = self.peak
                if p is None or p[0] != center or p[1] != fs:
                    self.peak = (center, fs, db, db)
                else:
                    self.peak = (center, fs, np.maximum(p[2], db), p[3] + 0.05 * (db - p[3]))
                if self.lines is not None:
                    self.lines.append(spec)
        for n in ("lines", "dfr", "audio", "frames", "aux", "sound"):
            q = getattr(c, n, None)
            if q and not isinstance(q, bool):
                if n == "lines" and self.lines is not None and q[0][:1] == b"W":
                    self.lines.extend(f for f in q if f[:1] == b"W")
                q.clear()

    def covers(self, lo: float, hi: float) -> bool:
        """Does the spectrum this application sends reach from ``lo`` to ``hi`` Hz?"""
        hw = self.app.hw
        fs = hw.get("sample_rate") or getattr(self.app, "sample_rate", 0)
        shows = self.app.id.split("-")[0] not in ("aprs", "adsb")
        return shows and hw["center_hz"] - 0.45 * fs <= lo and hi <= hw["center_hz"] + 0.45 * fs

    def energy(self, lo: float = 0.0, hi: float = 1e12) -> dict | None:
        """Strongest thing seen between two frequencies since ``peak`` was reset, if it stands out."""
        if self.peak is None:
            return None
        center, fs, top, avg = self.peak
        x = top - float(np.median(top))
        mid = len(x) // 2
        x[mid - 4:mid + 5] = -99.0                             # the spike most receivers have at the centre
        f = center + (np.arange(len(x)) - mid) * fs / len(x)
        x[(f < lo) | (f > hi)] = -99.0
        i = int(np.argmax(x))
        if x[i] < 10.0:
            return None
        return {"freq_hz": round(float(f[i])), "above_noise_db": round(float(top[i] - np.median(avg)), 1)}

    async def end(self, why: str) -> None:
        if self.ended:
            return
        self.ended = why
        self.task.cancel()
        self.on_end(self)
        app = self.app
        app.clients.discard(self.client)
        if not app.clients:
            if self.started and not self.client.ws.closed:
                await app.deactivate()
            else:
                app._schedule_idle()
