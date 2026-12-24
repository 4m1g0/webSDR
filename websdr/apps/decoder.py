"""Common part of the decoder apps (AIS, DMR, radiosondes, ...): receiver lifecycle, capture thread, spectrum, WebSocket.

A decoder app subclasses ``DecoderApp`` and provides:

* class attributes ``id``, ``title``, ``icon``, ``description``, ``static_dir`` (with ``index.html``), ``default_center_hz``,
  ``sample_rate`` (what the DSP wants, 1.024 MS/s or 2.4 MS/s are safe for every radio), ``need_hz`` (width around the centre that is
  really used; lets other apps share the receiver);
* ``configure(center_hz, fs)``: (re)build the DSP.  Called before the first ``process`` and after every retune, DSP lock held;
* ``process(iq) -> list[dict]``: capture thread, DSP lock held, ``iq`` is complex64.  The dicts are broadcast as JSON as they are
  (give each a ``"type"`` other than ``state`` / ``error``);
* optionally ``extra_state()`` (merged into the ``state`` message), ``backlog()`` (JSON messages a new client gets after its
  first ``state``), ``async command(client, msg)`` for its own client messages (raise ``ValueError`` for a bad one),
  ``routes(app)`` for HTTP endpoints and ``demo_install(device)`` for demo signals.

WebSocket ``/<id>/ws``.  Server -> client JSON ``state`` {running, error, demo, clients, hardware{center_hz, sample_rate, gain, ppm,
kind, name}, ...extra_state()} (every second and on changes), ``error`` {message}, plus the app's own.  Binary ``'S'`` spectrum frames as in
docs/websdr-spec.md (1024 bins) about 10 times per second, and ``'A'`` audio frames (``push_audio``) to clients that sent
``{"type":"audio","enabled":true}``.  Client -> server: ``{"type":"hardware","center_hz"?,"gain"?,"ppm"?}``, ``audio``, ``resume``.
"""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import struct
import threading
import time
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web

from .. import rates
from ..device import DeviceError
from .base import SdrApp
from .fm.dsp import NBINS, SpectrumAnalyzer

log = logging.getLogger("websdr.decoder")

BLOCKS_PER_SEC = 10
IDLE_SECONDS = 60.0
STATE_SECONDS = 1.0
_SPEC = struct.Struct("<BdfH")
_AUDIO = struct.Struct("<BIB")


class DecoderClient:
    def __init__(self, ws) -> None:
        self.ws = ws
        self.audio = False
        self.out: collections.deque = collections.deque(maxlen=2000)       # JSON texts
        self.sound: collections.deque = collections.deque(maxlen=60)
        self.spec: bytes | None = None
        self.wake = asyncio.Event()

    def send(self, msg: dict) -> None:
        self.out.append(json.dumps(msg))
        self.wake.set()


class DecoderApp(SdrApp):
    static_dir: Path
    default_center_hz = 100e6
    sample_rate = 1_024_000
    lower_rates: tuple = ()                  # others it can work with, for --max-rate
    need_hz = 200e3
    default_gain: float | None = None

    def __init__(self, manager, **opts) -> None:
        super().__init__(manager, **opts)
        self.sample_rate = rates.pick(self.sample_rate, (*self.lower_rates, self.sample_rate))
        self.hw = {"center_hz": float(self.default_center_hz), "gain": self.default_gain, "ppm": 0}
        self.clients: set[DecoderClient] = set()
        self.error: str | None = None
        self.device = None
        self.dsp_lock = threading.RLock()
        self._running = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._act_lock: asyncio.Lock | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._ticker: asyncio.Task | None = None
        self._spectrum = SpectrumAnalyzer(self.sample_rate, NBINS)

    # ------------------------------------------------------------ to be provided by the app
    def configure(self, center_hz: float, fs: float) -> None:
        raise NotImplementedError

    def process(self, iq: np.ndarray) -> list[dict]:
        raise NotImplementedError

    def extra_state(self) -> dict:
        return {}

    def backlog(self) -> list[dict]:
        return []

    async def command(self, client: DecoderClient, msg: dict) -> None:
        raise ValueError(f"unknown message type {msg.get('type')!r}")

    def routes(self, app: web.Application) -> None:
        pass

    # ------------------------------------------------------------ lifecycle
    def share_need(self, slot) -> tuple | None:
        return self.hw["center_hz"], self.sample_rate, self.need_hz

    async def activate(self, center_hz=None, gain=..., ppm=None, **_ignored) -> None:
        self._loop = asyncio.get_running_loop()
        if self._act_lock is None:
            self._act_lock = asyncio.Lock()
        async with self._act_lock:
            self._cancel_idle()
            if self._running:
                return
            if center_hz:
                self.hw["center_hz"] = float(center_hz)
            if gain is not ...:
                self.hw["gain"] = None if gain is None else float(gain)
            if ppm is not None:
                self.hw["ppm"] = int(ppm)
            hw = self.hw
            try:
                await self.manager.acquire(self, freq_hz=hw["center_hz"])
            except DeviceError as e:
                self.error = str(e)
                raise
            dev = self.manager.new_device()
            try:
                await self._loop.run_in_executor(None, lambda: dev.open(hw["center_hz"], self.sample_rate, hw["gain"], hw["ppm"]))
                with self.dsp_lock:
                    self.configure(hw["center_hz"], float(self.sample_rate))
            except Exception as e:
                self.error = str(e) or type(e).__name__
                try:
                    await self._loop.run_in_executor(None, dev.close)
                finally:
                    await self.manager.release(self)
                raise DeviceError(self.error) from e
            self.error, self.device = None, dev
            self._spectrum.reset(self.sample_rate)
            self._stop = threading.Event()
            self._running = True
            self._thread = threading.Thread(target=self._reader, args=(dev, self._stop), name=f"{self.id}-reader", daemon=True)
            self._thread.start()
            self._ticker = asyncio.ensure_future(self._tick())
        self.broadcast_state()

    async def deactivate(self) -> None:
        self._cancel_idle()
        if not self._running and self._thread is None and self.device is None:
            return
        self._running = False
        self._stop.set()
        dev, thread, ticker = self.device, self._thread, self._ticker
        self.device = self._thread = self._ticker = None
        if ticker is not None:
            ticker.cancel()
        loop = asyncio.get_running_loop()
        if dev is not None:
            await loop.run_in_executor(None, dev.close)
        if thread is not None:
            await loop.run_in_executor(None, lambda: thread.join(timeout=3))
        await self.manager.release(self)
        if self.clients and not self.error:
            self.error = "The receiver is in use by another application"
        self.broadcast_state()

    async def shutdown(self) -> None:
        for c in list(self.clients):
            await c.ws.close()
        await self.deactivate()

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

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(STATE_SECONDS)
            self.broadcast_state()

    # ------------------------------------------------------------ capture thread
    def _reader(self, dev, stop: threading.Event) -> None:
        loop = self._loop
        fs = int(self.sample_rate)
        try:
            while not stop.is_set():
                iq = dev.read(max(NBINS, fs // BLOCKS_PER_SEC))
                if stop.is_set():
                    break
                spec = None
                if self.clients:
                    line = self._spectrum.process(iq)
                    if line is not None:
                        spec = _SPEC.pack(ord("S"), self.hw["center_hz"], float(fs), NBINS) + line.tobytes()
                with self.dsp_lock:
                    msgs = self.process(iq)
                if spec is not None or msgs:
                    loop.call_soon_threadsafe(self._deliver, spec, msgs)
        except Exception as e:
            if not stop.is_set():
                log.warning("%s reader stopped: %s", self.id, e, exc_info=not isinstance(e, DeviceError))
                try:
                    loop.call_soon_threadsafe(self._on_reader_error, dev, str(e) or type(e).__name__)
                except RuntimeError:                  # the loop is closed: the server is going down
                    pass

    def _deliver(self, spec, msgs) -> None:
        texts = [json.dumps(m) for m in msgs or []]
        for c in self.clients:
            if spec is not None:
                c.spec = spec
            c.out.extend(texts)
            c.wake.set()

    def _on_reader_error(self, dev, msg: str) -> None:
        if self.device is not dev:
            return
        self.error = msg
        asyncio.ensure_future(self.deactivate())

    # ------------------------------------------------------------ talking to the clients (any thread for the push_* ones)
    def push(self, *msgs: dict) -> None:
        """Broadcast JSON messages from any thread (from ``process`` just return them)."""
        if self._loop is not None and msgs:
            try:
                self._loop.call_soon_threadsafe(self._deliver, None, list(msgs))
            except RuntimeError:
                pass

    def push_audio(self, rate: int, pcm: np.ndarray) -> None:
        """Mono int16 PCM for the clients that are listening; any thread."""
        if self._loop is None or not len(pcm):
            return
        data = _AUDIO.pack(ord("A"), int(rate), 1) + np.asarray(pcm, dtype="<i2").tobytes()

        def send():
            for c in self.clients:
                if c.audio:
                    c.sound.append(data)
                    c.wake.set()
        try:
            self._loop.call_soon_threadsafe(send)
        except RuntimeError:
            pass

    def state(self) -> dict:
        d = self.device
        return {"type": "state", "running": self._running, "error": self.error, "clients": len(self.clients),
                "demo": getattr(d, "kind", None) == "synthetic",
                "hardware": {**self.hw, "sample_rate": int(self.sample_rate), "kind": getattr(d, "kind", None) or "none",
                             "name": getattr(d, "name", None) or ""}, **self.extra_state()}

    def broadcast_state(self) -> None:
        if self.clients:
            self._deliver(None, [self.state()])

    def status(self) -> dict:
        return {"running": self._running, "clients": len(self.clients), "error": self.error, "center_hz": self.hw["center_hz"]}

    # ------------------------------------------------------------ hardware
    def _apply_hw(self, msg: dict) -> None:
        dev = self.device
        if msg.get("center_hz") is not None:
            f = float(msg["center_hz"])
            if not 1e6 <= f <= 6e9:
                raise ValueError("center_hz out of range")
            if dev is not None:
                dev.retune(f)
            with self.dsp_lock:
                self.hw["center_hz"] = f
                self.configure(f, float(self.sample_rate))
            self._spectrum.reset(self.sample_rate)
        if "gain" in msg:
            g = None if msg["gain"] is None else float(msg["gain"])
            if dev is not None:
                dev.set_gain(g)
            self.hw["gain"] = g
        if msg.get("ppm") is not None:
            p = int(msg["ppm"])
            if dev is not None:
                dev.set_ppm(p)
            self.hw["ppm"] = p

    async def set_hardware(self, **msg) -> None:
        await asyncio.get_running_loop().run_in_executor(None, self._apply_hw, msg)
        self.broadcast_state()

    # ------------------------------------------------------------ http / ws
    def subapp(self) -> web.Application:
        app = web.Application()

        async def index(_request):
            return web.FileResponse(self.static_dir / "index.html", headers={"Cache-Control": "no-cache"})

        async def status(_request):
            return web.json_response(self.status())
        app.router.add_get("/", index)
        app.router.add_get("/ws", self._ws)
        app.router.add_get("/api/status", status)
        self.routes(app)
        app.router.add_static("/static/", self.static_dir, follow_symlinks=False)
        return app

    async def _sender(self, c: DecoderClient) -> None:
        try:
            while True:
                await c.wake.wait()
                c.wake.clear()
                while c.out or c.sound or c.spec is not None:
                    if c.out:
                        await c.ws.send_str(c.out.popleft())
                    if c.sound:
                        await c.ws.send_bytes(c.sound.popleft())
                    if c.spec is not None:
                        data, c.spec = c.spec, None
                        await c.ws.send_bytes(data)
        except (ConnectionResetError, RuntimeError, asyncio.CancelledError):
            pass

    async def _ws(self, request: web.Request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 18)
        await ws.prepare(request)
        self._loop = asyncio.get_running_loop()
        c = DecoderClient(ws)
        c.send(self.state())
        for m in self.backlog():
            c.send(m)
        self.clients.add(c)
        self._cancel_idle()
        task = asyncio.ensure_future(self._sender(c))
        try:
            try:
                await self.activate()
            except (DeviceError, ValueError, OSError) as e:
                self.error = self.error or str(e)
            self.broadcast_state()
            async for m in ws:
                if m.type != WSMsgType.TEXT:
                    continue
                try:
                    msg = json.loads(m.data)
                    if not isinstance(msg, dict):
                        raise ValueError("JSON object expected")
                    kind = msg.get("type")
                    if kind == "hardware":
                        await self.set_hardware(**{k: msg[k] for k in ("center_hz", "gain", "ppm") if k in msg})
                    elif kind == "audio":
                        c.audio = bool(msg.get("enabled"))
                        c.sound.clear()
                    elif kind == "resume":
                        await self.activate()
                    else:
                        await self.command(c, msg)
                except (ValueError, TypeError, KeyError, DeviceError, OSError) as e:
                    c.send({"type": "error", "message": str(e) or type(e).__name__})
        finally:
            self.clients.discard(c)
            task.cancel()
            if not self.clients:
                self._schedule_idle()
        return ws
