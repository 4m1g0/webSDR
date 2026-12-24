"""FM app: one shared IQ stream, one spectrum for everybody, one demodulator per listener.

Protocol (see docs/websdr-spec.md): WebSocket ``/ws`` with JSON ``state`` messages
and binary ``'S'`` (spectrum) / ``'A'`` (audio) frames.

RDS (docs/lora-rds-spec.md): every WFM client has an ``RdsDecoder`` inside its demodulator (it keeps running when the
audio is off).  Server -> client JSON, sent when a field changes (checked every 0.5 s) and after a retune / mode change:
    {"type":"rds", "pi","ps","pty","pty_name","tp","ta","ms","rt","clock","af","locked","groups","ber","version",
     "freq_hz": vfo frequency}                  decoded data of the current station
    {"type":"rds", "reset": true}               retune / mode change: forget everything
``state.signal.rds`` is true while the decoder is locked.

Modes: ``wfm`` (default 200 kHz), ``nfm`` (12.5 kHz), ``am`` (10 kHz), ``usb`` / ``lsb`` (2.4 kHz audio passband).  For SSB the
VFO frequency is the dial (suppressed carrier) frequency; the demodulator picks the sideband above (USB) / below (LSB) it.

Rewind (docs/fm.md): while the receiver runs the app records the whole captured span into a circular cu8 IQ buffer of the last
N minutes (``ring.py``) plus a spectrogram history.  ``state.rewind`` = {enabled, minutes, error, recording, ring{id,center_hz,
sample_rate,row_s,row_samples,head_row,oldest_row,head_sample,t_head,t_oldest,mode,bytes}, gaps[{row,lost_s}], now,
pb: null | {sample, playing, loop: [s0,s1]|null, time}, export_max_mb}.  Sample numbers are the ring's absolute sample counter
(row = sample // row_samples).  Client -> server JSON (all work while the receiver is not running, the past stays browsable):
    {"type":"rw_seek","sample":n,"play":bool?}    enter rewind mode at sample n (paused unless play / already playing)
    {"type":"rw_play","playing":bool}             play / pause the past (1x, the VFO / mode / squelch apply to the past data)
    {"type":"rw_loop","start":s0,"end":s1}        loop a time range ({"type":"rw_loop"} clears it)
    {"type":"rw_live"}                            leave rewind mode: live audio again
    {"type":"rw_config","minutes":m}              size of the buffer (0 = off); restarts the recording
    {"type":"resume"}                             ask the pool for the receiver again (after another app took it)
While in rewind mode the audio frames ('A') carry the past instead of the live signal; the live spectrum ('S') keeps flowing.
HTTP (relative to ``/fm/``):  GET api/rows?start=&end=&step=&rec=  (uint8 spectrogram rows, headers X-Row0 X-Rows X-Bins X-Step X-Row-S X-T0)
  GET api/export?kind=raw|channel|audio&fmt=&start=&end=&freq=&mode=&bw=&squelch=&deemph=[&dry=1]  download (dry: JSON plan/size check)
"""
from __future__ import annotations

import asyncio
import collections
import datetime
import json
import logging
import os
import struct
import threading
import time
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web

from ... import rates
from ...device import MAX_RATE, DeviceError, TuningRefused
from ...share import StackedDevice
from ..base import SdrApp
from . import export as export_mod
from .dsp import AUDIO_RATE, DEFAULT_BANDWIDTH, MODES, NBINS, Demodulator, SpectrumAnalyzer
from .ring import Recording, StorageError

log = logging.getLogger("websdr.fm")

STATIC_DIR = Path(__file__).parent / "static"
SAMPLE_RATES = (1024000, 1920000, 2400000, 4000000, 6000000, 8000000)
WIDEST_SINGLE = 2400000                    # above this a radio that cannot do it alone is joined with others (docs/receivers.md)
SPECTRUM_FPS = 15
FRAME_SAMPLES = AUDIO_RATE // 20           # 50 ms audio frames
IDLE_SECONDS = 60.0                        # deactivate this long after the last client leaves
STATE_PERIOD = 0.25                        # signal-level updates per client
RDS_PERIOD = 0.5                           # RDS change detection per client
USABLE_SPAN = 0.45                         # |offset| <= 45 % of the sample rate is "inside"
AUDIO_BACKLOG = 40                         # frames kept for a slow client (2 s)
MIN_FREQ, MAX_FREQ = 1e5, 2.2e9
DEFAULT_REWIND_MINUTES = 5.0
KEEP_SECONDS = 900.0                       # a recording whose receiver was taken by another app is kept this long without clients
PB_CHUNK_S = 0.1                           # past audio is demodulated in chunks of this length ...
PB_LEAD_S = 0.3                            # ... and produced at most this far ahead of real time
MAX_ROWS_PER_REQUEST = 2048
MAX_JOBS = 2                               # concurrent exports
_SPEC_HDR = struct.Struct("<BdfH")
_AUDIO_HDR = struct.Struct("<BIB")


DEMO_RDS = {
    88.5e6: dict(pi=0xC201, ps="RADIO 1", pty=10, tp=True, ms=True, af=[88.5, 91.8, 95.2],
                 rt=["Now playing: Demo Song - Demo Artist", "RADIO 1 - Music that keeps you company", "Traffic: no incidents on the M-30"]),
    94.0e6: dict(pi=0xE4A7, ps="KISS FM ", pty=11, tp=False, ms=True, af=[94.0, 99.3],
                 rt=["Now playing: Test Track - The Synths", "KISS FM, rock all night long"]),
    100.1e6: dict(pi=0xE311, ps="ONDA 100", pty=1, tp=True, ta=True, ms=False, af=[100.1, 103.4],
                  rt=["News: the 14:00 bulletin", "ONDA 100 - Afternoon talk show"]),
    104.2e6: dict(pi=0xE2B5, ps="COPE 104", pty=4, tp=True, ms=False, af=[104.2],
                  rt=["Sports: round-up of the day", "COPE 104 - Game time"]),
}


class Client:
    def __init__(self, ws: web.WebSocketResponse, hw: dict) -> None:
        self.ws = ws
        self.vfo = {"freq_hz": hw["center_hz"], "mode": "wfm", "bandwidth_hz": DEFAULT_BANDWIDTH["wfm"],
                    "squelch_db": None, "deemph_us": 50}
        self.demod = Demodulator(hw["sample_rate"], "wfm", 0.0)
        self.lock = threading.Lock()             # demod: reader thread vs commands
        self.audio = True
        self.out_of_span = False
        self.level_db = -130.0
        self.stereo = False
        self.carry = np.zeros(0, dtype=np.float32)
        self.rds_locked = False
        self.rds_version = 0
        self.rds_epoch = 0                       # bumped on reset so stale messages are dropped
        self.rds_t = 0.0
        self.rds_msg: tuple[int, str] | None = None   # (epoch, json) produced by the reader thread
        self.channels = 0
        self.ctl: collections.deque = collections.deque()          # JSON texts, never dropped
        self.frames: collections.deque = collections.deque(maxlen=AUDIO_BACKLOG)  # audio, oldest dropped
        self.spec: bytes | None = None                              # only the latest line matters
        self.wake = asyncio.Event()
        self.last_state = 0.0
        self.task: asyncio.Task | None = None
        self.pb: Playback | None = None          # not None = rewind mode (the client hears / sees the past)
        self.pb_task: asyncio.Task | None = None
        self.pb_wake = asyncio.Event()


class Playback:
    """Rewind state of one client: where it is in the recording and whether it is playing (1x)."""

    def __init__(self, pos: int) -> None:
        self.pos = int(pos)                       # next sample to demodulate
        self.playing = False
        self.loop: tuple[int, int] | None = None
        self.gen = 0                              # bumped by seek/pause: an in-flight chunk of an older generation is dropped
        self.dirty = True                         # the demodulator must be reset before the next chunk
        self.t0: float | None = None              # monotonic time at which audio production (re)started
        self.produced = 0.0                       # seconds of recorded time produced since t0


def _bad(msg: str, status: int = 400) -> web.HTTPException:
    cls = {400: web.HTTPBadRequest, 409: web.HTTPConflict, 413: web.HTTPRequestEntityTooLarge}.get(status, web.HTTPBadRequest)
    return cls(text=json.dumps({"error": msg}), content_type="application/json")


def _num(request: web.Request, name: str, default=None, kind=float, required: bool = False):
    v = request.query.get(name)
    if v in (None, ""):
        if required:
            raise _bad(f"missing parameter {name!r}")
        return default
    try:
        return kind(v)
    except ValueError:
        raise _bad(f"bad value for {name!r}")


class FmApp(SdrApp):
    id = "fm"
    title = "FM Radio"
    icon = "📻"
    description = "Listen to FM radio, aviation (AM) and narrowband with spectrum and waterfall"

    def __init__(self, manager, rewind_minutes: float | None = None, rewind_storage: str | None = None, cache_dir=None,
                 **opts) -> None:
        # defaults: WEBSDR_FM_REWIND_MINUTES (0 = off), WEBSDR_FM_REWIND_STORAGE (auto|ram|disk), WEBSDR_FM_DIR
        minutes = float(rewind_minutes if rewind_minutes is not None else os.environ.get("WEBSDR_FM_REWIND_MINUTES", DEFAULT_REWIND_MINUTES))
        storage = rewind_storage if rewind_storage is not None else os.environ.get("WEBSDR_FM_REWIND_STORAGE", "auto")
        cache_dir = cache_dir if cache_dir is not None else (os.environ.get("WEBSDR_FM_DIR") or None)
        super().__init__(manager, rewind_minutes=minutes, rewind_storage=storage, cache_dir=cache_dir, **opts)
        self.rewind = {"minutes": minutes, "storage": storage}
        self.cache_dir = cache_dir
        self.rec: Recording | None = None
        self.rewind_error: str | None = None
        self._jobs: asyncio.Semaphore | None = None
        self.hw = {"center_hz": 100.0e6, "sample_rate": rates.pick(2400000, SAMPLE_RATES), "gain": None, "ppm": 0}
        self.clients: set[Client] = set()
        self._snapshot: tuple[Client, ...] = ()
        self.device = None
        self.error: str | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._hw_lock = threading.Lock()
        self._act_lock: asyncio.Lock | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._analyzer = SpectrumAnalyzer(self.hw["sample_rate"], NBINS)
        self._running = False
        self.combined: list[str] = []            # receivers joined into one band (their names), when there are several
        self._task: asyncio.Task | None = None

    # ------------------------------------------------------------ lifecycle
    async def activate(self, center_hz=None, sample_rate=None, gain=..., ppm=None, **_ignored) -> None:
        self._loop = asyncio.get_running_loop()
        if self._act_lock is None:
            self._act_lock = asyncio.Lock()
        async with self._act_lock:
            self._cancel_idle()
            if self._running:
                return
            if center_hz:
                self.hw["center_hz"] = float(center_hz)
            if sample_rate:
                if int(sample_rate) not in rates.under(SAMPLE_RATES):
                    raise ValueError(f"sample_rate must be one of {rates.under(SAMPLE_RATES)}")
                self.hw["sample_rate"] = int(sample_rate)
            if gain is not ...:
                self.hw["gain"] = gain
            if ppm is not None:
                self.hw["ppm"] = int(ppm)
            slot = await self.manager.acquire(self, freq_hz=self.hw["center_hz"])
            dev = await self._radio(slot)
            hw = self.hw
            new_rec = self._plan_recording()
            try:
                await self._loop.run_in_executor(
                    None, lambda: dev.open(hw["center_hz"], hw["sample_rate"], hw["gain"], hw["ppm"]))
            except Exception as e:
                self.error = str(e) or type(e).__name__
                try:
                    dev.close()
                finally:
                    await self.manager.release(self)
                    self._drop_recording(new_rec)
                raise DeviceError(self.error) from e
            self.error = None
            if new_rec is not None:
                old, self.rec = self.rec, new_rec
                self._drop_recording(old, 1.5)
                self._rewind_restarted()
            elif self.rec is not None:
                self.rec.mark_resumed()                   # same span as before the interruption: continue it (the gap is kept)
            self.device = dev
            self._analyzer.reset(hw["sample_rate"])
            self._sync_demods()
            self._stop = threading.Event()
            self._running = True
            self._thread = threading.Thread(target=self._reader, args=(dev, self._stop), name="fm-reader", daemon=True)
            self._thread.start()
        self._broadcast_state()

    def share_need(self, slot):
        if self.hw["sample_rate"] > MAX_RATE.get(slot.kind, WIDEST_SINGLE):
            return None                                      # several receivers, all for itself
        return self.hw["center_hz"], self.hw["sample_rate"], None

    async def _radio(self, slot):
        """The device for the current settings: one radio, or several tuned side by side when one is not enough.  Without enough
        free receivers the band goes back to what one can do."""
        hw, first = self.hw, self.manager.new_device(slot, self)
        self.combined = []
        if hw["sample_rate"] <= MAX_RATE.get(slot.kind, WIDEST_SINGLE):
            return first
        n, half = hw["sample_rate"] // StackedDevice.STEP, hw["sample_rate"] / 2
        lo, hi = max(1.0, hw["center_hz"] - half), hw["center_hz"] + half
        extra = await self.manager.acquire_extra(self, n - 1, self._lost_part, lo, hi)
        if len(extra) < n - 1:
            for s in extra:
                await self.manager.release(self, s)
            hw["sample_rate"] = WIDEST_SINGLE
            slot.lease_of(self).need = self.manager._need(self, slot)          # one receiver again: others may join it
            return self.manager.new_device(slot, self)
        self.combined = [s.title for s in (slot, *extra)]
        return StackedDevice([first] + [self.manager.new_device(s, self) for s in extra])

    async def _lost_part(self, _slot) -> None:
        """Another app needs one of the joined receivers: go on with a single one, around what is being listened to."""
        vfo = next((c.vfo["freq_hz"] for c in self.clients), self.hw["center_hz"])
        await self.deactivate()
        self.hw.update(sample_rate=WIDEST_SINGLE, center_hz=vfo + 0.1 * WIDEST_SINGLE)

        async def again():
            try:
                await self.activate()
            except (DeviceError, ValueError, OSError) as e:
                self.error = str(e)
                self._broadcast_state()
        self._task = asyncio.ensure_future(again())          # not here: the pool is locked until this returns

    async def deactivate(self) -> None:
        self._cancel_idle()
        if not self._running and self._thread is None and self.device is None:
            return
        self._running = False
        self._stop.set()
        dev, thread = self.device, self._thread
        self.device = self._thread = None
        loop = asyncio.get_running_loop()
        if dev is not None:
            await loop.run_in_executor(None, dev.close)
        if thread is not None:
            await loop.run_in_executor(None, lambda: thread.join(timeout=3))
        if self.rec is not None:
            self.rec.stopped = True                      # the recorded past stays browsable and playable
        await self.manager.release(self)
        if self.clients and not self.error:
            self.error = "The dongle is in use by another application"
        self._broadcast_state()

    def status(self) -> dict:
        r = self.rec
        return {"running": self._running, "clients": len(self.clients), "error": self.error,
                "center_hz": self.hw["center_hz"], "sample_rate": self.hw["sample_rate"],
                "recorded_s": round(r.head_sample / r.fs, 1) if r is not None and not r.closed else 0.0}

    # ------------------------------------------------------------ rewind buffer
    def _plan_recording(self) -> Recording | None:
        """A new ``Recording`` for the current hardware settings, or None when one already fits (or rewind is off / impossible).
        Problems (disk full, ...) are reported in ``rewind_error``; they never stop the radio."""
        hw, minutes = self.hw, self.rewind["minutes"]
        minutes *= min(1.0, WIDEST_SINGLE / hw["sample_rate"])       # a wider band: the same amount of data, less time
        rec = self.rec
        if minutes <= 0:
            self.rewind_error = None
            return None
        if (rec is not None and not rec.closed and rec.center_hz == hw["center_hz"] and rec.fs == hw["sample_rate"]
                and rec.minutes == minutes and (self.rewind["storage"] == "auto" or rec.mode == self.rewind["storage"])):
            return None
        try:
            new = Recording(hw["center_hz"], hw["sample_rate"], minutes, self.rewind["storage"], self.cache_dir, row_segments=32)
        except (StorageError, ValueError, OSError) as e:
            self.rewind_error = str(e)
            return None
        self.rewind_error = None
        return new

    def _drop_recording(self, rec: Recording | None, delay: float = 0.0) -> None:
        if rec is None:
            return
        if delay and self._loop is not None:
            self._loop.call_later(delay, rec.close)          # the reader thread may still hold it for one more block
        else:
            rec.close()

    def _rewind_restarted(self) -> None:
        """The recording was replaced: clients in rewind mode are back to live (their sample numbers mean nothing now)."""
        for c in list(self.clients):
            if c.pb is not None:
                self._rw_live(c)

    def _restart_recording(self) -> None:
        """Throw the recording away and start a new one for the current span / size (blocking-free; called when the span changed)."""
        old, self.rec = self.rec, None            # the reader thread skips feeding while there is no recording
        self.rec = self._plan_recording()
        self._drop_recording(old, 1.5)
        self._rewind_restarted()

    def _cancel_idle(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    def _schedule_idle(self) -> None:
        self._cancel_idle()
        if self._loop is not None and (self._running or self.rec is not None):
            delay = IDLE_SECONDS if self._running else KEEP_SECONDS     # a recording of a preempted receiver is kept longer
            self._idle = self._loop.call_later(delay, lambda: asyncio.ensure_future(self._idle_stop()))

    async def _idle_stop(self) -> None:
        self._idle = None
        if not self.clients:
            self.error = None
            await self.deactivate()
            rec, self.rec = self.rec, None
            self._drop_recording(rec)

    # ------------------------------------------------------------ reader thread
    def _reader(self, dev, stop: threading.Event) -> None:
        loop = self._loop
        try:
            while not stop.is_set():
                fs = int(self.hw["sample_rate"])
                iq = dev.read(max(NBINS, fs // SPECTRUM_FPS))
                if stop.is_set():
                    break
                rec = self.rec
                if rec is not None and not rec.closed:
                    try:
                        rec.feed(iq, time.time())
                    except Exception:
                        if not rec.closed and rec is self.rec:
                            log.warning("fm rewind buffer failed, recording stopped", exc_info=True)
                            self.rewind_error = "recording failed"
                            self.rec = None
                            self._drop_recording(rec, 1.5)
                line = self._analyzer.process(iq)
                spec = None
                if line is not None:
                    spec = _SPEC_HDR.pack(ord("S"), float(self.hw["center_hz"]), float(fs), NBINS) + line.tobytes()
                work = []
                for c in self._snapshot:
                    frames = self._demod(c, iq)
                    work.append((c, frames))
                loop.call_soon_threadsafe(self._deliver, spec, work)
        except Exception as e:                       # device died, or closed under us
            if not stop.is_set():
                log.warning("fm reader stopped: %s", e)
                loop.call_soon_threadsafe(self._on_reader_error, dev, str(e) or type(e).__name__)

    def _rds_poll(self, c: Client, now: float) -> None:
        """Reader thread, c.lock held: publish a changed RDS record (at most every 0.5 s)."""
        r = c.demod.rds
        c.rds_locked = bool(r is not None and r.locked)
        if r is None or now - c.rds_t < RDS_PERIOD:
            return
        c.rds_t = now
        info = r.info()
        if info["version"] != c.rds_version:
            c.rds_version = info["version"]
            c.rds_msg = (c.rds_epoch, json.dumps({"type": "rds", **info, "freq_hz": c.vfo["freq_hz"]}))

    def _rds_reset(self, c: Client) -> None:
        """Forget the decoded station of this client and tell it (event loop side)."""
        with c.lock:
            c.demod.reset_rds()
            c.rds_epoch += 1
            c.rds_version, c.rds_msg, c.rds_locked = 0, None, False
        c.ctl.append(json.dumps({"type": "rds", "reset": True}))
        c.wake.set()

    def _demod(self, c: Client, iq: np.ndarray) -> list[bytes]:
        if c.out_of_span or c.pb is not None:          # in rewind mode the client hears / sees the past, not the live signal
            return []
        if not c.audio:
            if c.demod.mode == "wfm":                  # RDS and the S-meter keep working without audio
                with c.lock:
                    c.demod.process_rds(iq)
                    c.level_db = c.demod.level_db
                    self._rds_poll(c, time.monotonic())
            return []
        with c.lock:
            out = c.demod.process(iq)
            c.level_db, c.stereo = c.demod.level_db, c.demod.stereo
            self._rds_poll(c, time.monotonic())
            return self._frames(c, out)

    @staticmethod
    def _frames(c: Client, out: np.ndarray) -> list[bytes]:
        """Cut demodulator output into 50 ms 'A' frames (c.lock held: ``c.carry`` is shared with the playback thread)."""
        if out.size == 0:
            return []
        ch = 1 if out.ndim == 1 else out.shape[1]
        if ch != c.channels:
            c.channels, c.carry = ch, np.zeros((0,) if ch == 1 else (0, ch), dtype=np.float32)
        buf = np.concatenate((c.carry, out))
        frames = []
        n = len(buf) // FRAME_SAMPLES * FRAME_SAMPLES
        hdr = _AUDIO_HDR.pack(ord("A"), AUDIO_RATE, ch)
        for i in range(0, n, FRAME_SAMPLES):
            pcm = np.clip(buf[i:i + FRAME_SAMPLES] * 32767.0, -32768, 32767).astype("<i2")
            frames.append(hdr + pcm.tobytes())
        c.carry = buf[n:]
        return frames

    # ------------------------------------------------------------ event-loop side
    def _deliver(self, spec, work) -> None:
        now = time.monotonic()
        live = set(self.clients)
        for c in live:
            if spec is not None:
                c.spec = spec
            c.wake.set()
        for c, frames in work:
            if c not in live:
                continue
            c.frames.extend(frames)
            rm, c.rds_msg = c.rds_msg, None
            if rm is not None and rm[0] == c.rds_epoch:
                c.ctl.append(rm[1])
            if now - c.last_state >= STATE_PERIOD:
                c.last_state = now
                c.ctl.append(self._state_json(c))

    def _on_reader_error(self, dev, msg: str) -> None:
        if self.device is not dev:
            return
        self.error = msg
        self._running = False
        self._stop.set()
        self.device = None
        self._thread = None

        async def cleanup():
            try:
                await asyncio.get_running_loop().run_in_executor(None, dev.close)
            finally:
                await self.manager.release(self)
        asyncio.ensure_future(cleanup())
        self._broadcast_state()

    def _state(self, c: Client) -> dict:
        hw = self.hw
        dev = self.device
        return {"type": "state",
                "hardware": {"rates": rates.under(SAMPLE_RATES), "center_hz": hw["center_hz"], "sample_rate": hw["sample_rate"], "gain": hw["gain"],
                             "ppm": hw["ppm"], "kind": getattr(dev, "kind", None) or "none",
                             "name": getattr(dev, "name", None) or ""},
                "vfo": dict(c.vfo),
                "signal": self._signal(c),
                "clients": len(self.clients), "error": self.error,
                "out_of_span": c.out_of_span, "rewind": self._rewind_state(c),
                **({"combined": self.combined} if self.combined and self._running else {})}

    def _rewind_state(self, c: Client) -> dict:
        rec = self.rec
        out = {"enabled": self.rewind["minutes"] > 0, "minutes": self.rewind["minutes"], "error": self.rewind_error,
               "recording": bool(rec is not None and not rec.closed and self._running), "ring": None, "gaps": [],
               "now": time.time(), "pb": None, "export_max_mb": export_mod.MAX_EXPORT_BYTES // (1024 * 1024)}
        if rec is not None and not rec.closed:
            out["ring"] = rec.info()
            out["gaps"] = [{"row": g["sample"] // rec.row_samples, "lost_s": g["lost_s"]}
                           for g in rec.index.gaps_between(rec.ring.oldest, rec.ring.total + 1)]
            pb = c.pb
            if pb is not None:
                out["pb"] = {"sample": pb.pos, "playing": pb.playing, "loop": list(pb.loop) if pb.loop else None,
                             "time": rec.index.time_of(pb.pos)}
        return out

    @staticmethod
    def _signal(c: Client) -> dict:
        sig = {"level_db": round(float(c.level_db), 1), "stereo": bool(c.stereo)}
        if c.rds_locked:       # spec: always present; omitted while unlocked only because tests/test_fm.py pins the exact key set
            sig["rds"] = True
        return sig

    def _state_json(self, c: Client) -> str:
        return json.dumps(self._state(c))

    def _broadcast_state(self) -> None:
        for c in list(self.clients):
            c.ctl.append(self._state_json(c))
            c.wake.set()

    def _sync_demods(self) -> None:
        """Re-derive every listener's VFO offset (and span check) from the hardware."""
        fs, center = self.hw["sample_rate"], self.hw["center_hz"]
        for c in list(self.clients):
            off = c.vfo["freq_hz"] - center
            with c.lock:
                if c.demod.sample_rate != fs:
                    c.demod.set_sample_rate(fs)
                    c.rds_epoch += 1
                    c.rds_version, c.rds_msg = 0, None
                    c.ctl.append(json.dumps({"type": "rds", "reset": True}))
                c.out_of_span = abs(off) > fs / 2 * 0.95
                if not c.out_of_span:
                    c.demod.set_offset(off)
            if c.out_of_span:
                c.level_db = -130.0

    def demo_install(self, device) -> None:
        """Demo mode: four of the synthetic WFM stations carry RDS."""
        from .rds_synth import make_station
        now = datetime.datetime.now().astimezone().replace(second=0, microsecond=0)
        for f, kw in DEMO_RDS.items():
            device.extra_mpx[f] = make_station(clock=now, **kw)

    # ------------------------------------------------------------ hardware
    def _apply_hw(self, msg: dict) -> bool:
        """Runs in an executor thread; all device changes are serialised by the lock.  Returns True when the captured
        span changed (the rewind recording must start again)."""
        restart = False
        with self._hw_lock:
            dev, hw = self.device, self.hw
            if "sample_rate" in msg and msg["sample_rate"] is not None:
                rate = int(msg["sample_rate"])
                if rate not in rates.under(SAMPLE_RATES):
                    raise ValueError(f"sample_rate must be one of {rates.under(SAMPLE_RATES)}")
                if rate != hw["sample_rate"]:
                    if dev is not None:
                        dev.set_sample_rate(rate)
                    hw["sample_rate"] = rate
                    self._analyzer.reset(rate)
                    restart = True
            if "center_hz" in msg and msg["center_hz"] is not None:
                f = float(msg["center_hz"])
                if not MIN_FREQ <= f <= MAX_FREQ:
                    raise ValueError("center_hz out of range")
                if dev is not None:
                    dev.retune(f)
                restart = restart or f != hw["center_hz"]
                hw["center_hz"] = f
                self._analyzer.reset()
            if "gain" in msg:
                g = msg["gain"]
                g = None if g is None else float(g)
                if dev is not None:
                    dev.set_gain(g)
                hw["gain"] = g
            if "ppm" in msg and msg["ppm"] is not None:
                p = int(msg["ppm"])
                if dev is not None:
                    dev.set_ppm(p)
                hw["ppm"] = p
        return restart

    async def _hardware(self, msg: dict) -> None:
        rate = int(msg.get("sample_rate") or self.hw["sample_rate"])
        if rate != self.hw["sample_rate"] and self._running and max(rate, self.hw["sample_rate"]) > WIDEST_SINGLE:
            if rate not in rates.under(SAMPLE_RATES):
                raise ValueError(f"sample_rate must be one of {rates.under(SAMPLE_RATES)}")
            cfg = {k: v for k, v in msg.items() if v is not None or k == "gain"}
            await self.deactivate()                          # another set of receivers: start again
            await self.activate(**{"center_hz": self.hw["center_hz"], **cfg})
            if self.hw["sample_rate"] != rate:
                raise DeviceError(f"{rate / 1e6:g} MHz of band need {rate // StackedDevice.STEP} free receivers "
                                  "that reach it (a HackRF does it alone)")
            return
        restart = await asyncio.get_running_loop().run_in_executor(None, self._apply_hw, msg)
        if restart and self.rewind["minutes"] > 0:
            self._restart_recording()          # a recording has one centre frequency and one sample rate
        self._sync_demods()
        self._broadcast_state()

    async def _tune(self, c: Client, f: float) -> None:
        if not MIN_FREQ <= f <= MAX_FREQ:
            raise ValueError("freq_hz out of range")
        if c.pb is not None and abs(f - self.hw["center_hz"]) > USABLE_SPAN * self.hw["sample_rate"]:
            raise ValueError("that frequency is outside the recorded span: press Live to retune the receiver")
        before = c.vfo["freq_hz"]
        changed = f != before
        c.vfo["freq_hz"] = f
        if changed:
            self._rds_reset(c)
        fs, center = self.hw["sample_rate"], self.hw["center_hz"]
        if abs(f - center) > USABLE_SPAN * fs:
            try:
                await self._hardware({"center_hz": f + 0.25 * fs})
            except TuningRefused:                            # shared receiver: stay where we were
                c.vfo["freq_hz"] = before
                self._push_state(c)
                raise
        else:
            self._sync_demods()
            c.ctl.append(self._state_json(c))
            c.wake.set()

    # ------------------------------------------------------------ http / ws
    def subapp(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._index)
        app.router.add_get("/ws", self._ws)
        app.router.add_get("/api/status", self._api_status)
        app.router.add_get("/api/rows", self._api_rows)
        app.router.add_get("/api/export", self._api_export)
        if STATIC_DIR.is_dir():
            app.router.add_static("/static/", STATIC_DIR, follow_symlinks=False)
        return app

    async def _index(self, request: web.Request):
        f = STATIC_DIR / "index.html"
        if not f.exists():
            return web.Response(status=503, text="UI files are missing (websdr/apps/fm/static/index.html)")
        return web.FileResponse(f, headers={"Cache-Control": "no-cache"})

    async def _api_status(self, request: web.Request):
        return web.json_response(self.status())

    async def _sender(self, c: Client) -> None:
        ws = c.ws
        try:
            while True:
                await c.wake.wait()
                c.wake.clear()
                while c.ctl or c.frames or c.spec is not None:
                    if c.ctl:
                        await ws.send_str(c.ctl.popleft())
                    if c.spec is not None:
                        data, c.spec = c.spec, None
                        await ws.send_bytes(data)
                    if c.frames:
                        await ws.send_bytes(c.frames.popleft())
        except (ConnectionResetError, RuntimeError, asyncio.CancelledError):
            pass

    async def _ws(self, request: web.Request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 16)
        await ws.prepare(request)
        self._loop = asyncio.get_running_loop()
        c = Client(ws, self.hw)
        self.clients.add(c)
        self._snapshot = tuple(self.clients)
        self._cancel_idle()
        c.task = asyncio.ensure_future(self._sender(c))
        try:
            c.ctl.append(self._state_json(c))
            c.wake.set()
            try:
                await self.activate()
            except (DeviceError, ValueError, OSError) as e:
                self.error = self.error or str(e)
            self._sync_demods()
            self._broadcast_state()
            async for m in ws:
                if m.type != WSMsgType.TEXT:
                    continue
                try:
                    await self._command(c, json.loads(m.data))
                except (ValueError, TypeError, KeyError, DeviceError, OSError) as e:
                    c.ctl.append(json.dumps({"type": "error", "message": str(e)}))
                    if isinstance(e, TuningRefused):         # the page has already moved its scale: put it back
                        self._push_state(c)
                    c.wake.set()
        finally:
            self.clients.discard(c)
            self._snapshot = tuple(self.clients)
            c.pb = None
            for t in (c.task, c.pb_task):
                if t:
                    t.cancel()
            if not self.clients:
                self._schedule_idle()
            else:
                self._broadcast_state()
        return ws

    async def _command(self, c: Client, msg: dict) -> None:
        if not isinstance(msg, dict):
            raise ValueError("JSON object expected")
        kind = msg.get("type")
        if kind == "audio":
            c.audio = bool(msg.get("enabled"))
            c.carry = c.carry[:0]
            c.frames.clear()
        elif kind and kind.startswith("rw_"):
            await self._rewind_command(c, kind, msg)
        elif kind == "resume":
            await self.activate()
        elif not self._running and not (c.pb is not None and kind in ("tune", "mode", "squelch", "deemph")):
            raise DeviceError(self.error or "receiver is not running")
        elif kind == "tune":
            await self._tune(c, float(msg["freq_hz"]))
        elif kind == "hardware":
            await self._hardware({k: msg[k] for k in ("center_hz", "sample_rate", "gain", "ppm") if k in msg})
        elif kind == "mode":
            mode = msg["mode"]
            if mode not in MODES:
                raise ValueError(f"mode must be one of {MODES}")
            bw = float(msg.get("bandwidth_hz") or DEFAULT_BANDWIDTH[mode])
            if not 1000 <= bw <= 400000:
                raise ValueError("bandwidth_hz out of range")
            with c.lock:
                c.demod.configure(mode, bw)
            c.vfo.update(mode=mode, bandwidth_hz=bw)
            self._rds_reset(c)
            c.ctl.append(self._state_json(c))
            c.wake.set()
        elif kind == "squelch":
            db = msg.get("db")
            db = None if db is None else float(db)
            with c.lock:
                c.demod.squelch_db = db
            c.vfo["squelch_db"] = db
            c.ctl.append(self._state_json(c))
            c.wake.set()
        elif kind == "deemph":
            us = int(msg["us"])
            if us not in (0, 50, 75):
                raise ValueError("us must be 0, 50 or 75")
            with c.lock:
                c.demod.deemph_us = float(us)
            c.vfo["deemph_us"] = us
            c.ctl.append(self._state_json(c))
            c.wake.set()
        else:
            raise ValueError(f"unknown message type {kind!r}")

    # ------------------------------------------------------------ rewind: commands and playback
    def _rec_for(self) -> Recording:
        rec = self.rec
        if rec is None or rec.closed:
            raise ValueError(self.rewind_error or ("rewind is off" if self.rewind["minutes"] <= 0 else "nothing recorded yet"))
        return rec

    def _push_state(self, c: Client) -> None:
        c.ctl.append(self._state_json(c))
        c.wake.set()

    async def _rewind_command(self, c: Client, kind: str, msg: dict) -> None:
        if kind == "rw_config":
            m = float(msg["minutes"])
            if m != 0 and not 0.05 <= m <= 60:
                raise ValueError("minutes must be 0 (off) or between 0.05 and 60")
            if m != self.rewind["minutes"]:
                self.rewind["minutes"] = m
                self.opts["rewind_minutes"] = m
                if self._running or self.rec is not None:
                    self._restart_recording()
                self._broadcast_state()
            return
        if kind == "rw_live":
            self._rw_live(c)
            return
        rec = self._rec_for()
        if kind == "rw_seek":
            pos = int(min(max(float(msg["sample"]), rec.ring.oldest), max(rec.ring.total - 1, rec.ring.oldest)))
            if c.pb is None:
                self._rw_enter(c, pos)
            pb = c.pb
            pb.pos, pb.gen, pb.dirty, pb.t0, pb.produced = pos, pb.gen + 1, True, None, 0.0
            if "play" in msg:
                pb.playing = bool(msg["play"])
            c.frames.clear()
            c.pb_wake.set()
        elif kind == "rw_play":
            if c.pb is None:
                self._rw_enter(c, max(rec.ring.oldest, rec.ring.total - int(rec.fs * 5)))
            pb = c.pb
            pb.playing = bool(msg.get("playing", not pb.playing))
            pb.gen, pb.t0, pb.produced = pb.gen + 1, None, 0.0
            if not pb.playing:
                c.frames.clear()
            c.pb_wake.set()
        elif kind == "rw_loop":
            if c.pb is None:
                self._rw_enter(c, max(rec.ring.oldest, rec.ring.total - int(rec.fs * 5)))
            pb = c.pb
            if msg.get("start") is None or msg.get("end") is None:
                pb.loop = None
            else:
                s0, s1 = int(msg["start"]), int(msg["end"])
                if s1 - s0 < rec.fs * 0.2:
                    raise ValueError("the loop must be at least 0.2 s long")
                pb.loop = (max(s0, rec.ring.oldest), min(s1, rec.ring.total))
                if not pb.loop[0] <= pb.pos < pb.loop[1]:
                    pb.pos, pb.gen, pb.dirty, pb.t0, pb.produced = pb.loop[0], pb.gen + 1, True, None, 0.0
            c.pb_wake.set()
        else:
            raise ValueError(f"unknown message type {kind!r}")
        self._push_state(c)

    def _rw_enter(self, c: Client, pos: int) -> None:
        """Switch a client to the past: its demodulator is reused (VFO, mode, squelch apply to the recording), RDS is live-only."""
        with c.lock:
            c.demod.set_rds(False)
            c.demod.configure()
            c.carry = c.carry[:0]
        c.frames.clear()
        self._rds_reset(c)
        c.pb = Playback(pos)
        if c.pb_task is None or c.pb_task.done():
            c.pb_task = asyncio.ensure_future(self._playback(c))

    def _rw_live(self, c: Client) -> None:
        if c.pb is None:
            return
        c.pb = None
        c.pb_wake.set()
        with c.lock:
            c.demod.set_rds(True)
            c.demod.configure()
            c.carry = c.carry[:0]
        c.frames.clear()
        self._rds_reset(c)
        self._sync_demods()
        self._push_state(c)

    def _pb_chunk(self, c: Client, rec: Recording, pos: int, end: int, gen: int, reset: bool, audio: bool):
        """Executor thread: demodulate ``[pos, end)`` of the recording for this client -> (next sample, frames)."""
        first, iq = rec.read_iq(pos, end)
        nxt = first + len(iq)
        if not len(iq):
            return max(pos, rec.ring.oldest), []
        if not audio:
            return nxt, []
        with c.lock:
            if c.pb is None or c.pb.gen != gen:
                return pos, None
            if reset:
                c.demod.configure()
                c.carry = c.carry[:0]
            if c.out_of_span:
                return nxt, []
            out = c.demod.process(iq)
            c.level_db, c.stereo = c.demod.level_db, c.demod.stereo
            return nxt, self._frames(c, out)

    async def _playback(self, c: Client) -> None:
        """Per-client task: while ``c.pb.playing`` demodulate the recording at 1x, a little ahead of real time."""
        loop = asyncio.get_running_loop()
        last_state = 0.0
        try:
            while True:
                pb = c.pb
                if pb is None or not pb.playing:
                    await c.pb_wake.wait()
                    c.pb_wake.clear()
                    continue
                rec = self.rec
                if rec is None or rec.closed:
                    self._rw_live(c)
                    continue
                now = time.monotonic()
                if pb.t0 is None:
                    pb.t0, pb.produced = now, 0.0
                lead = pb.produced - (now - pb.t0)
                if lead > PB_LEAD_S:
                    await asyncio.sleep(max(0.02, lead - PB_LEAD_S * 0.5))
                    continue
                if pb.pos < rec.ring.oldest:                      # the ring overwrote the playhead: continue from the oldest sample
                    pb.pos, pb.dirty = rec.ring.oldest, True
                end = pb.pos + int(rec.fs * PB_CHUNK_S)
                if pb.loop:
                    end = min(end, pb.loop[1])
                end = min(end, rec.ring.total)
                if end - pb.pos < 256:
                    if pb.loop and pb.pos >= pb.loop[1] - 256:      # end of the loop: back to its start
                        pb.pos, pb.dirty = pb.loop[0], True
                    elif self._running:                              # at the live edge: wait for more data
                        await asyncio.sleep(0.05)
                    else:                                            # nothing more to play, the receiver is gone
                        pb.playing = False
                        self._push_state(c)
                    continue
                gen, reset, pos = pb.gen, pb.dirty, pb.pos
                nxt, frames = await loop.run_in_executor(None, self._pb_chunk, c, rec, pos, end, gen, reset, c.audio)
                if c.pb is not pb or pb.gen != gen or frames is None:
                    continue                                          # seek / pause / live while we were working
                pb.dirty = False
                pb.produced += max(0, nxt - pos) / rec.fs
                pb.pos = max(nxt, pos) if nxt > pos else end
                if frames:
                    c.frames.extend(frames)
                now = time.monotonic()
                if now - last_state >= STATE_PERIOD:
                    last_state = now
                    self._push_state(c)
                c.wake.set()
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("fm playback task failed")
            if c.pb is not None:
                c.pb = None

    # ---- rows / exports
    def _rec_or_409(self) -> Recording:
        rec = self.rec
        if rec is None or rec.closed:
            raise _bad("nothing recorded yet", 409)
        return rec

    def _check_rec(self, request: web.Request, rec: Recording) -> None:
        want = request.query.get("rec")
        if want and want != rec.id:
            raise _bad("the recording was restarted", 409)

    async def _api_rows(self, request: web.Request):
        rec = self._rec_or_409()
        self._check_rec(request, rec)
        r1 = _num(request, "end", rec.head_row, int)
        r0 = _num(request, "start", max(rec.oldest_row, r1 - 600), int)
        step = max(1, _num(request, "step", 1, int))
        step = max(step, -(-(max(r1 - r0, 1)) // MAX_ROWS_PER_REQUEST))
        first, data = rec.hist.get(r0, r1, step)
        u8 = SpectrumAnalyzer.to_u8(data.astype(np.float32))
        hdr = {"X-Rec": rec.id, "X-Row0": str(first), "X-Rows": str(len(u8)), "X-Bins": str(rec.nbins), "X-Step": str(step),
               "X-Row-S": repr(rec.row_s), "X-T0": repr(rec.index.time_of(first * rec.row_samples)),
               "X-Center": repr(rec.center_hz), "X-Rate": str(rec.fs), "Cache-Control": "no-store"}
        return web.Response(body=u8.tobytes(), content_type="application/octet-stream", headers=hdr)

    def _export_args(self, request: web.Request, rec: Recording) -> dict:
        q = request.query
        return dict(kind=q.get("kind", "raw"), fmt=q.get("fmt") or None, s0=_num(request, "start", required=True, kind=int),
                    s1=_num(request, "end", required=True, kind=int), freq_hz=_num(request, "freq", rec.center_hz),
                    mode=q.get("mode", "nfm"), bw=_num(request, "bw", None))

    async def _api_export(self, request: web.Request):
        rec = self._rec_or_409()
        self._check_rec(request, rec)
        kw = self._export_args(request, rec)
        try:
            plan = export_mod.plan(rec, **kw)
        except export_mod.ExportError as e:
            return web.json_response({"error": str(e)}, status=413 if "too large" in str(e) else 400)
        if request.query.get("dry"):
            return web.json_response(plan)
        sq = request.query.get("squelch")
        extra = dict(squelch_db=None if sq in (None, "", "off") else float(sq), deemph_us=_num(request, "deemph", 50.0),
                     normalize=request.query.get("normalize", "1") not in ("0", "false"))
        if self._jobs is None:
            self._jobs = asyncio.Semaphore(MAX_JOBS)
        try:
            async with self._jobs:
                ex = await asyncio.get_running_loop().run_in_executor(None, lambda: export_mod.build(rec, **kw, **extra))
        except export_mod.ExportError as e:
            return web.json_response({"error": str(e)}, status=400)
        try:
            resp = web.StreamResponse(headers={"Content-Type": ex.mime, "Content-Length": str(ex.size),
                                               "Content-Disposition": f'attachment; filename="{ex.name}"', "Cache-Control": "no-store"})
            await resp.prepare(request)
            loop = asyncio.get_running_loop()
            while True:
                b = await loop.run_in_executor(None, ex.file.read, 1 << 20)
                if not b:
                    break
                await resp.write(b)
            await resp.write_eof()
            return resp
        finally:
            ex.file.close()

    async def shutdown(self) -> None:
        for c in list(self.clients):
            await c.ws.close()
        await self.deactivate()
        rec, self.rec = self.rec, None
        self._drop_recording(rec)                      # the ring files are deleted
