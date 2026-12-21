"""Incremental speech decoding for the web backend.

`LiveVoice` has the same duck-type as `voice.VoiceSink` (frame / tick / finish) so it can be plugged into
`Decoder.voice`. Instead of waiting for the end of a talk-spurt it re-decodes the growing spurt from its start every
~0.6 s of new frames (the ETSI codec is causal, so the prefix output is identical) and publishes only the new samples
to the hub. Spurts are split every 25 s so the re-decode cost stays bounded.
"""
from __future__ import annotations

import queue
import threading

import numpy as np

SAMPLE_RATE = 8000
FRAME_SECONDS = 0.06        # one traffic burst = two 30 ms speech frames = 480 samples
GAP_SECONDS = 0.8           # silence on a traffic channel that ends a talk-spurt
MAX_SPURT_SECONDS = 25.0
REDECODE_FRAMES = 10        # ~0.6 s of new frames between incremental decodes
MIN_FRAMES = 4              # ignore blips shorter than ~0.25 s
BAD_LIMIT = 0.5


class _Spurt:
    __slots__ = ("sid", "tn", "key", "start_t", "last_t", "frames", "published", "mode", "queued",
                 "final", "scheduled_n", "done")

    def __init__(self, sid, tn, key, start_t):
        self.sid, self.tn, self.key, self.start_t, self.last_t = sid, tn, key, start_t, start_t
        self.frames: list[np.ndarray] = []
        self.published = 0       # samples already published
        self.mode = None         # None until first decode, then "audio" or "bad"
        self.queued = False
        self.final = False
        self.scheduled_n = 0
        self.done = False


class LiveVoice:
    def __init__(self, hub, speech=None, t0: float = 0.0, speed: float = 1.0):
        if speech is None:
            from .. import codec
            speech = codec.SpeechDecoder()
        self.hub = hub
        self.speech = speech
        self.t0 = t0            # hub wall time that corresponds to stream time 0
        self.speed = speed      # stream seconds per wall second (1.0 for live)
        self._open: dict = {}
        self._split_from: dict = {}
        self._lock = threading.Lock()
        self._jobs: queue.Queue = queue.Queue()
        self._counter = 0
        self._stop = False
        self._worker = threading.Thread(target=self._run, name="live-voice", daemon=True)
        self._worker.start()

    # ------------------------------------------------------------------ Decoder.voice interface
    def wall(self, t: float) -> float:
        return self.t0 + t / self.speed

    def frame(self, key, type4: np.ndarray, t: float) -> None:
        self.tick(t)
        sp = self._open.get(key)
        if sp is not None and len(sp.frames) * FRAME_SECONDS >= MAX_SPURT_SECONDS:
            self._close(key)
            sp = None
        if sp is None:
            self._counter += 1
            tn = int(key[0]) if isinstance(key, tuple) else int(key)
            start = t
            prev = self._split_from.pop(key, None)
            if prev is not None:       # continuation of a split spurt: keep the audio timeline contiguous
                start = prev
            sp = _Spurt(f"{tn}-{self._counter}", tn, key, start)
            self._open[key] = sp
        sp.frames.append(type4)
        sp.last_t = t
        if len(sp.frames) - sp.scheduled_n >= REDECODE_FRAMES:
            self._schedule(sp, final=False)

    def tick(self, t: float) -> None:
        for key in [k for k, v in self._open.items() if t - v.last_t > GAP_SECONDS]:
            self._close(key)

    def finish(self) -> None:
        for key in list(self._open):
            self._close(key)
        self._jobs.join()

    def stop(self) -> None:
        self.finish()
        self._stop = True
        self._jobs.put(None)

    # ------------------------------------------------------------------ internals
    def _close(self, key) -> None:
        sp = self._open.pop(key)
        if len(sp.frames) * FRAME_SECONDS >= MAX_SPURT_SECONDS:
            # split: the next spurt on this key starts where this one ends on the audio timeline
            self._split_from[key] = sp.start_t + len(sp.frames) * FRAME_SECONDS
        if len(sp.frames) >= MIN_FRAMES or sp.published:
            self._schedule(sp, final=True)

    def _schedule(self, sp: _Spurt, final: bool) -> None:
        with self._lock:
            if final:
                sp.final = True
            sp.scheduled_n = len(sp.frames)
            if sp.queued:
                return
            sp.queued = True
        self._jobs.put(sp)

    def _run(self) -> None:
        while True:
            sp = self._jobs.get()
            if sp is None:
                self._jobs.task_done()
                return
            try:
                with self._lock:
                    sp.queued = False
                    frames = list(sp.frames)
                    final = sp.final
                self._decode_and_publish(sp, frames, final)
            except Exception as e:  # one bad call must not stop the radio
                try:
                    from ..decoder import Event
                    self.hub.on_event(Event("info", f"voice decoding failed: {e}"))
                except Exception:
                    pass
            finally:
                self._jobs.task_done()

    def _decode_and_publish(self, sp: _Spurt, frames: list, final: bool) -> None:
        if not frames:
            return
        pcm, bad = self.speech.decode(frames)
        start = self.wall(sp.start_t)
        if sp.mode is None:
            sp.mode = "bad" if bad > BAD_LIMIT else "audio"
        if sp.mode == "bad":
            self.hub.publish_audio(sp.tn, sp.sid, start, None, duration=len(frames) * FRAME_SECONDS,
                                   ok=False, final=final)
            return
        new = np.asarray(pcm[sp.published:], dtype=np.int16)
        sp.published += len(new)
        self.hub.publish_audio(sp.tn, sp.sid, start, new, ok=True, final=final)
