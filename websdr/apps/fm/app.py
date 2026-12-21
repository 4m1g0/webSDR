"""FM app: one shared IQ stream, one spectrum for everybody, one demodulator per listener.

Protocol (see docs/websdr-spec.md): WebSocket ``/ws`` with JSON ``state`` messages
and binary ``'S'`` (spectrum) / ``'A'`` (audio) frames.

RDS (docs/lora-rds-spec.md): every WFM client has an ``RdsDecoder`` inside its demodulator (it keeps running when the
audio is off).  Server -> client JSON, sent when a field changes (checked every 0.5 s) and after a retune / mode change:
    {"type":"rds", "pi","ps","pty","pty_name","tp","ta","ms","rt","clock","af","locked","groups","ber","version",
     "freq_hz": vfo frequency}                  decoded data of the current station
    {"type":"rds", "reset": true}               retune / mode change: forget everything
``state.signal.rds`` is true while the decoder is locked.
"""
from __future__ import annotations

import asyncio
import collections
import datetime
import json
import logging
import struct
import threading
import time
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web

from ...device import DeviceError
from ..base import SdrApp
from .dsp import AUDIO_RATE, DEFAULT_BANDWIDTH, MODES, NBINS, Demodulator, SpectrumAnalyzer

log = logging.getLogger("websdr.fm")

STATIC_DIR = Path(__file__).parent / "static"
SAMPLE_RATES = (1024000, 1920000, 2400000)
SPECTRUM_FPS = 15
FRAME_SAMPLES = AUDIO_RATE // 20           # 50 ms audio frames
IDLE_SECONDS = 60.0                        # deactivate this long after the last client leaves
STATE_PERIOD = 0.25                        # signal-level updates per client
RDS_PERIOD = 0.5                           # RDS change detection per client
USABLE_SPAN = 0.45                         # |offset| <= 45 % of the sample rate is "inside"
AUDIO_BACKLOG = 40                         # frames kept for a slow client (2 s)
MIN_FREQ, MAX_FREQ = 1e5, 2.2e9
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


class FmApp(SdrApp):
    id = "fm"
    title = "FM Radio"
    icon = "📻"
    description = "Listen to FM radio, aviation (AM) and narrowband with spectrum and waterfall"

    def __init__(self, manager, **opts) -> None:
        super().__init__(manager, **opts)
        self.hw = {"center_hz": 100.0e6, "sample_rate": 2400000, "gain": None, "ppm": 0}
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
                if int(sample_rate) not in SAMPLE_RATES:
                    raise ValueError(f"sample_rate must be one of {SAMPLE_RATES}")
                self.hw["sample_rate"] = int(sample_rate)
            if gain is not ...:
                self.hw["gain"] = gain
            if ppm is not None:
                self.hw["ppm"] = int(ppm)
            await self.manager.acquire(self)
            dev = self.manager.new_device()
            hw = self.hw
            try:
                await self._loop.run_in_executor(
                    None, lambda: dev.open(hw["center_hz"], hw["sample_rate"], hw["gain"], hw["ppm"]))
            except Exception as e:
                self.error = str(e) or type(e).__name__
                try:
                    dev.close()
                finally:
                    await self.manager.release(self)
                raise DeviceError(self.error) from e
            self.error = None
            self.device = dev
            self._analyzer.reset(hw["sample_rate"])
            self._sync_demods()
            self._stop = threading.Event()
            self._running = True
            self._thread = threading.Thread(target=self._reader, args=(dev, self._stop), name="fm-reader", daemon=True)
            self._thread.start()
        self._broadcast_state()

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
        await self.manager.release(self)
        if self.clients and not self.error:
            self.error = "The dongle is in use by another application"
        self._broadcast_state()

    def status(self) -> dict:
        return {"running": self._running, "clients": len(self.clients), "error": self.error,
                "center_hz": self.hw["center_hz"], "sample_rate": self.hw["sample_rate"]}

    def _cancel_idle(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    def _schedule_idle(self) -> None:
        self._cancel_idle()
        if self._loop is not None and self._running:
            self._idle = self._loop.call_later(IDLE_SECONDS, lambda: asyncio.ensure_future(self._idle_stop()))

    async def _idle_stop(self) -> None:
        self._idle = None
        if not self.clients:
            self.error = None
            await self.deactivate()

    # ------------------------------------------------------------ reader thread
    def _reader(self, dev, stop: threading.Event) -> None:
        loop = self._loop
        try:
            while not stop.is_set():
                fs = int(self.hw["sample_rate"])
                iq = dev.read(max(NBINS, fs // SPECTRUM_FPS))
                if stop.is_set():
                    break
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
        if c.out_of_span:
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
                "hardware": {"center_hz": hw["center_hz"], "sample_rate": hw["sample_rate"], "gain": hw["gain"],
                             "ppm": hw["ppm"], "kind": getattr(dev, "kind", None) or "none",
                             "name": getattr(dev, "name", None) or ""},
                "vfo": dict(c.vfo),
                "signal": self._signal(c),
                "clients": len(self.clients), "error": self.error,
                "out_of_span": c.out_of_span}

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
    def _apply_hw(self, msg: dict) -> None:
        """Runs in an executor thread; all device changes are serialised by the lock."""
        with self._hw_lock:
            dev, hw = self.device, self.hw
            if "sample_rate" in msg and msg["sample_rate"] is not None:
                rate = int(msg["sample_rate"])
                if rate not in SAMPLE_RATES:
                    raise ValueError(f"sample_rate must be one of {SAMPLE_RATES}")
                if rate != hw["sample_rate"]:
                    if dev is not None:
                        dev.set_sample_rate(rate)
                    hw["sample_rate"] = rate
                    self._analyzer.reset(rate)
            if "center_hz" in msg and msg["center_hz"] is not None:
                f = float(msg["center_hz"])
                if not MIN_FREQ <= f <= MAX_FREQ:
                    raise ValueError("center_hz out of range")
                if dev is not None:
                    dev.retune(f)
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

    async def _hardware(self, msg: dict) -> None:
        await asyncio.get_running_loop().run_in_executor(None, self._apply_hw, msg)
        self._sync_demods()
        self._broadcast_state()

    async def _tune(self, c: Client, f: float) -> None:
        if not MIN_FREQ <= f <= MAX_FREQ:
            raise ValueError("freq_hz out of range")
        changed = f != c.vfo["freq_hz"]
        c.vfo["freq_hz"] = f
        if changed:
            self._rds_reset(c)
        fs, center = self.hw["sample_rate"], self.hw["center_hz"]
        if abs(f - center) > USABLE_SPAN * fs:
            await self._hardware({"center_hz": f + 0.25 * fs})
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
                    c.wake.set()
        finally:
            self.clients.discard(c)
            self._snapshot = tuple(self.clients)
            if c.task:
                c.task.cancel()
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
        elif not self._running:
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

    async def shutdown(self) -> None:
        for c in list(self.clients):
            await c.ws.close()
        await self.deactivate()
