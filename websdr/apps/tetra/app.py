"""TETRA app: wraps the tetra_sdr web layer (Hub + RadioWorker/DemoSource) as a WebSDR app."""
from __future__ import annotations

import asyncio
import time

from aiohttp import web

from ... import rates
from ...device import DeviceError

from tetra_sdr.sources import DEFAULT_OFFSET, DEFAULT_RATE, LOWER_RATES
from tetra_sdr.web import server as tserver
from tetra_sdr.web.hub import Hub

from ..base import SdrApp
from .transcript import TetraTranscript


class TetraApp(SdrApp):
    id = "tetra"
    title = "TETRA"
    icon = "📡"
    description = "TETRA decoder (TMO/DMO) with call audio and per-channel buffer"

    def __init__(self, manager, demo: bool = False, retention_min: float = 30.0, **opts) -> None:
        super().__init__(manager, **opts)
        self.demo_default = demo
        self.rate = rates.pick(DEFAULT_RATE, (*LOWER_RATES, DEFAULT_RATE))
        self.offset = LOWER_RATES.get(self.rate, DEFAULT_OFFSET)
        self.retention_min = retention_min
        self.hub = Hub(carrier="", retention=retention_min * 60.0)
        self.worker = None
        self._cfg: dict = {}                    # last start parameters, to come back after losing the receiver
        self.freq_mhz: float | None = None
        self.source: str | None = None
        self.transcript = TetraTranscript(self.hub)         # speech-to-text log of the calls (see transcript.py)

    def attach_transcription(self, get_store, get_stt) -> None:
        """Give the transcript log its storage and the shared Whisper service (called by the scanner app / ``cli.make_apps``)."""
        self._tr_args = (get_store, get_stt)
        self.transcript.get_store, self.transcript.get_stt = get_store, get_stt

    def make_instance(self, n: int):
        inst = type(self)(self.manager, demo=self.demo_default, retention_min=self.retention_min, **self.opts)
        inst.base_id, inst.instance_no = self.id, n
        inst.id, inst.title = f"{self.id}-{n}", f"{self.title} #{n}"
        inst.device_pref = "auto"
        if getattr(self, "_tr_args", None):
            inst.attach_transcription(*self._tr_args)
        return inst

    # ---- lifecycle
    async def activate(self, freq_mhz: float | None = None, gain: float | None = None, ppm: int = 0,
                       demo: bool | None = None, **_ignored) -> None:
        demo = self.demo_default if demo is None else bool(demo)
        freq = float(freq_mhz) if freq_mhz else None
        if not demo and (freq is None or not 30.0 <= freq <= 2000.0):
            raise ValueError("freq_mhz is required (30 to 2000)")
        self._tune_hz = None if demo else freq * 1e6
        slot = await self.manager.acquire(self, freq_hz=self._tune_hz)
        pooled = slot.kind != "rtl" or bool(slot.remote) or slot.lease_of(self).need is not None or slot.bias     # else: its own rtl_sdr process
        self._cfg = {"freq_mhz": freq_mhz, "gain": gain, "ppm": ppm, "demo": demo}
        try:
            await self._stop_worker()
            if not self.manager.holds(self):       # another app took the receiver while the old worker was stopping
                raise DeviceError("receiver taken by another application")
            hub = self.hub
            hub.carrier = "demo" if demo else f"{freq:.3f} MHz"
            if demo:
                worker = tserver.DemoSource(hub, speed=1.0)
            else:
                worker = tserver.RadioWorker(hub, freq_hz=freq * 1e6, gain=gain, rate=self.rate, offset=self.offset,
                                           ppm=int(ppm or 0) + (0 if pooled else slot.ppm),     # new_device adds it itself
                                           device=slot.index or 0,        # rtl_sdr -d <index> (the lease keeps rtl_tcp off it)
                                           sdr_device=self.manager.new_device(slot, self) if pooled else None)
            worker.start()
            self.transcript.start(since=time.time())
            self.worker, self.freq_mhz, self.source = worker, (None if demo else freq), ("demo" if demo else "rtl")
        except BaseException:                  # never keep the receiver of a decoder that did not start
            await self.manager.release(self)
            raise

    def share_need(self, slot):
        f = getattr(self, "_tune_hz", None)
        if f is None:
            return None
        return f - self.offset, self.rate, 2 * abs(self.offset) + 50e3

    def restart_cfg(self) -> dict:
        return dict(self._cfg)

    async def _stop_worker(self) -> None:
        w, self.worker = self.worker, None
        if w is not None:
            w.stop()
            await asyncio.get_running_loop().run_in_executor(None, lambda: w.join(timeout=5))

    async def deactivate(self) -> None:
        self.transcript.stop()
        await self._stop_worker()
        self.freq_mhz = self.source = None
        await self.manager.release(self)

    def status(self) -> dict:
        w = self.worker
        running = bool(w is not None and w.is_alive())
        out = {"running": running, "freq_mhz": self.freq_mhz if running else None,
               "source": self.source if running else None}
        err = getattr(w, "error", None)
        if err:
            out["error"] = str(err)
        return out

    # ---- http
    def subapp(self) -> web.Application:
        app = tserver.create_app(self.hub, None)        # no token check: the shell enforces it

        async def api_start(request: web.Request):
            try:
                cfg = await request.json() if request.can_read_body else {}
                if not isinstance(cfg, dict):
                    raise ValueError("JSON object expected")
                await self.activate(freq_mhz=cfg.get("freq_mhz"), gain=cfg.get("gain"), ppm=cfg.get("ppm") or 0,
                                    demo=cfg.get("demo"))
            except (ValueError, TypeError) as e:
                return web.json_response({"error": str(e)}, status=400)
            return web.json_response(self.status())

        async def api_stop(request: web.Request):
            await self.deactivate()
            return web.json_response(self.status())

        async def api_status(request: web.Request):
            return web.json_response(self.status())

        app.router.add_post("/api/start", api_start)
        app.router.add_post("/api/stop", api_stop)
        app.router.add_get("/api/status", api_status)
        self.transcript.routes(app)
        return app
