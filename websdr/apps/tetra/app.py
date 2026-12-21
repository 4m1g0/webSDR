"""TETRA app: wraps the tetra_sdr web layer (Hub + RadioWorker/DemoSource) as a WebSDR app."""
from __future__ import annotations

import asyncio

from aiohttp import web

from tetra_sdr.web import server as tserver
from tetra_sdr.web.hub import Hub

from ..base import SdrApp


class TetraApp(SdrApp):
    id = "tetra"
    title = "TETRA"
    icon = "📡"
    description = "TETRA decoder (TMO/DMO) with call audio and per-channel buffer"

    def __init__(self, manager, demo: bool = False, retention_min: float = 30.0, **opts) -> None:
        super().__init__(manager, **opts)
        self.demo_default = demo
        self.retention_min = retention_min
        self.hub = Hub(carrier="", retention=retention_min * 60.0)
        self.worker = None
        self.freq_mhz: float | None = None
        self.source: str | None = None

    def make_instance(self, n: int):
        inst = type(self)(self.manager, demo=self.demo_default, retention_min=self.retention_min, **self.opts)
        inst.base_id, inst.instance_no = self.id, n
        inst.id, inst.title = f"{self.id}-{n}", f"{self.title} #{n}"
        inst.device_pref = "auto"
        return inst

    # ---- lifecycle
    async def activate(self, freq_mhz: float | None = None, gain: float | None = None, ppm: int = 0,
                       demo: bool | None = None, **_ignored) -> None:
        demo = self.demo_default if demo is None else bool(demo)
        freq = float(freq_mhz) if freq_mhz else None
        if not demo and (freq is None or not 30.0 <= freq <= 2000.0):
            raise ValueError("freq_mhz is required (30 to 2000)")
        slot = await self.manager.acquire(self)
        await self._stop_worker()
        hub = self.hub
        hub.carrier = "demo" if demo else f"{freq:.3f} MHz"
        if demo:
            worker = tserver.DemoSource(hub, speed=1.0)
        else:
            worker = tserver.RadioWorker(hub, freq_hz=freq * 1e6, gain=gain, ppm=int(ppm or 0),
                                       device=slot.index or 0)        # rtl_sdr -d <index> (the lease keeps rtl_tcp off it)
        worker.start()
        self.worker, self.freq_mhz, self.source = worker, (None if demo else freq), ("demo" if demo else "rtl")

    async def _stop_worker(self) -> None:
        w, self.worker = self.worker, None
        if w is not None:
            w.stop()
            await asyncio.get_running_loop().run_in_executor(None, lambda: w.join(timeout=5))

    async def deactivate(self) -> None:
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
        return app
