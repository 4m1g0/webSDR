"""Antennas app: designer, station calculator and "my antennas".  It never takes a receiver.

HTTP (all under ``/antennas/``), JSON; errors are ``{"error": text}`` with status 400 (invalid), 404, 413 or 500 (cannot save):
  ``GET  /api/info``             types with their parameters, band presets, cables, connectors, noise environments, bands of the apps
  ``POST /api/design``           {type, freq_hz, params?, tune?, preset?} -> dimensions, impedance, SWR sweep, patterns, drawing, notes
  ``POST /api/station``          {freq_hz, coax, length_m, ...} -> cable loss, noise figure with and without amplifier, path loss
  ``GET/POST /api/antennas``     list ({antennas, problem, saved}) / add one -> the antenna with its ``id``
  ``GET/PUT/DELETE /api/antennas/{id}``   PUT accepts any subset of the fields
  ``GET  /api/export``, ``POST /api/import[?replace=1]``   whole catalogue
Which receiver uses which antenna is kept by the shell (``POST /api/devices/{slot}`` with ``antenna`` and ``band``).
"""
from __future__ import annotations

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from aiohttp import web

from ..base import SdrApp
from .analyse import analyse_json
from .catalogue import MAX_ANTENNAS, NUMBERS, POLS, Catalogue, default_path
from .designs import presets_info, types_info
from .station import CONNECTORS, COAX, NOISE_ENV, station

log = logging.getLogger("websdr.antennas")
STATIC_DIR = Path(__file__).parent / "static"
MAX_BODY = 512 * 1024
MAX_PENDING = 16                                                          # calculations queued at the same time, for all browsers
# Typical bands of the apps in Hz: the page warns when no antenna covers one.  Apps that go everywhere (analyzer, transmitter) have none.
APP_BANDS = {"fm": (87.5e6, 108e6), "tetra": (380e6, 400e6), "adsb": (1089e6, 1091e6), "aprs": (144.79e6, 144.81e6), "ism": (433.05e6, 434.79e6),
             "lora": (863e6, 870e6), "sat": (137e6, 138e6), "ais": (161.95e6, 162.05e6), "sonde": (400e6, 406e6), "radiosonde": (400e6, 406e6)}


def _error(e, status: int = 400) -> web.Response:
    return web.json_response({"error": str(e)}, status=status)


async def _body(request: web.Request):
    raw = await request.read()                                            # the shell itself stops at 1 MiB
    if len(raw) > MAX_BODY:
        raise web.HTTPRequestEntityTooLarge(MAX_BODY, len(raw))
    try:
        return json.loads(raw)
    except ValueError:
        raise ValueError("invalid JSON") from None


async def _object(request: web.Request) -> dict:
    b = await _body(request)
    if not isinstance(b, dict):
        raise ValueError("JSON object expected")
    return b


@web.middleware
async def _errors(request: web.Request, handler):
    try:
        return await handler(request)
    except web.HTTPRequestEntityTooLarge:
        return _error("the request is too large", 413)
    except KeyError:
        return _error("unknown antenna", 404)
    except (ValueError, RecursionError) as e:
        return _error(e)
    except OSError as e:
        log.warning("cannot save the catalogue: %s", e)
        return _error(f"the catalogue could not be saved: {e.strerror or e}", 500)


class AntennasApp(SdrApp):
    id = "antennas"
    uses_receiver = False
    title = "Antennas"
    icon = "📶"
    description = "Antenna designer with simulation, cable and noise calculator, and the catalogue of your antennas"

    def __init__(self, manager, demo: bool = False, path=None, **opts) -> None:
        super().__init__(manager, **opts)
        self.demo = demo
        self.catalogue = Catalogue(path or (None if demo else default_path()))
        self._pool: ThreadPoolExecutor | None = None
        self._pending = 0

    def make_instance(self, n: int):
        raise NotImplementedError("the antennas page needs no receiver, one is enough")

    async def activate(self, **_ignored) -> None:
        """Nothing to start."""

    async def deactivate(self) -> None:
        """Nothing to stop."""

    async def shutdown(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def status(self) -> dict:
        return {"running": False}

    def subapp(self) -> web.Application:
        app = web.Application(middlewares=[_errors])
        r = app.router
        r.add_get("/", self._index)
        r.add_get("/api/info", self._info)
        r.add_post("/api/design", self._design)
        r.add_post("/api/station", self._station)
        r.add_get("/api/antennas", self._list)
        r.add_post("/api/antennas", self._add)
        r.add_get("/api/antennas/{id}", self._get)
        r.add_put("/api/antennas/{id}", self._update)
        r.add_delete("/api/antennas/{id}", self._delete)
        r.add_get("/api/export", self._export)
        r.add_post("/api/import", self._import)
        r.add_static("/static", STATIC_DIR, show_index=False)
        return app

    async def _index(self, request):
        return web.FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    async def _info(self, request):
        return web.json_response({"types": types_info(), "presets": presets_info(), "coax": list(COAX), "connectors": list(CONNECTORS),
                                  "noise": list(NOISE_ENV), "polarisations": POLS, "limits": {k: v[:2] for k, v in NUMBERS.items()},
                                  "max_antennas": MAX_ANTENNAS, "app_bands": APP_BANDS})

    async def _design(self, request):
        b = await _object(request)
        kind, f, params, preset = b.get("type"), b.get("freq_hz"), b.get("params"), b.get("preset")
        if self._pending >= MAX_PENDING:
            return _error("busy: too many calculations at once, try again", 503)
        if self._pool is None:
            self._pool = ThreadPoolExecutor(2, thread_name_prefix="antennas")
        self._pending += 1
        try:
            text = await asyncio.get_running_loop().run_in_executor(self._pool, analyse_json, kind, f, params, b.get("tune") is True,
                                                                    preset if isinstance(preset, str) else None)
        finally:
            self._pending -= 1
        return web.Response(text=text, content_type="application/json")

    async def _station(self, request):
        return web.json_response(station(await _object(request)))

    async def _list(self, request):
        return web.json_response({"antennas": self.catalogue.list(), "problem": self.catalogue.problem, "saved": self.catalogue.path is not None})

    async def _get(self, request):
        a = self.catalogue.get(request.match_info["id"])
        return web.json_response(a) if a else _error("unknown antenna", 404)

    async def _add(self, request):
        return web.json_response(self.catalogue.add(await _object(request)), status=201)

    async def _update(self, request):
        return web.json_response(self.catalogue.update(request.match_info["id"], await _object(request)))

    async def _delete(self, request):
        self.catalogue.remove(request.match_info["id"])
        return web.json_response({"removed": request.match_info["id"]})

    async def _export(self, request):
        return web.Response(text=json.dumps(self.catalogue.export(), indent=1, ensure_ascii=False), content_type="application/json",
                            headers={"Content-Disposition": 'attachment; filename="websdr-antennas.json"'})

    async def _import(self, request):
        n = self.catalogue.load(await _body(request), request.query.get("replace") == "1")
        return web.json_response({"imported": n, "antennas": self.catalogue.list()})
