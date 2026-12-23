"""Antennas app: designer, station calculator, "my antennas" and the field test.  Only the field test takes a receiver.

HTTP (all under ``/antennas/``), JSON; errors are ``{"error": text}`` with status 400 (invalid), 404, 413 or 500 (cannot save):
  ``GET  /api/info``             types with their parameters, band presets, cables, connectors, noise environments, bands of the apps
  ``POST /api/design``           {type, freq_hz, params?, tune?, preset?} -> dimensions, impedance, SWR sweep, patterns, drawing, notes
  ``POST /api/station``          {freq_hz, coax, length_m, ...} -> cable loss, noise figure with and without amplifier, path loss
  ``GET/POST /api/antennas``     list ({antennas, problem, saved}) / add one -> the antenna with its ``id``
  ``GET/PUT/DELETE /api/antennas/{id}``   PUT accepts any subset of the fields
  ``GET  /api/export``, ``POST /api/import[?replace=1]``   whole catalogue
Field test (``measure.py``):
  ``GET/POST /api/tests``, ``GET/PUT/DELETE /api/tests/{id}``, ``GET /api/tests/{id}/csv``   tests and their settings
  ``POST /api/tests/{id}/runs``, ``PUT/DELETE /api/tests/{id}/runs/{run}``   an antenna of the test {antenna_id | name, reference_dbi?}
  ``POST /api/tests/{id}/runs/{run}/measure``   {position: 0.. | "check"}: answers when the level is measured (up to a minute for bursts)
  ``POST /api/tests/cancel``, ``POST /api/tests/{id}/open`` (tunes a receiver; then ``/ws`` keeps it), ``POST /api/tests/close``,
  ``POST /api/tests/{id}/autogain``
  ``/ws``: ``state`` and ``S`` spectrum frames (see ``decoder.py``) and ``level`` {db, snr_db, peak_dbfs, clipped, progress}
Which receiver uses which antenna is kept by the shell (``POST /api/devices/{slot}`` with ``antenna`` and ``band``).
"""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from aiohttp import web

from ...device import DeviceError
from ..decoder import DecoderApp
from . import measure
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
        return _error("unknown antenna or test", 404)
    except DeviceError as e:
        return _error(e, 503)
    except (ValueError, RecursionError) as e:
        return _error(e)
    except OSError as e:
        log.warning("cannot save: %s", e)
        return _error(f"it could not be saved: {e.strerror or e}", 500)


class AntennasApp(DecoderApp):
    id = "antennas"
    uses_receiver = False                                                 # no receiver selector of the shell: the field test has its own
    static_dir = STATIC_DIR
    sample_rate = 1_024_000
    OFFSET = 200e3                                                        # the receiver is tuned this far above, away from its DC spike
    title = "Antennas"
    icon = "📶"
    description = "Antenna designer with simulation, field test of real antennas, cable and noise calculator, and the catalogue of your antennas"

    def __init__(self, manager, demo: bool = False, path=None, **opts) -> None:
        super().__init__(manager, **opts)
        self.demo = demo
        self.catalogue = Catalogue(path or (None if demo else default_path()))
        p = self.catalogue.path
        self.tests = measure.Tests(p and p.with_name("antenna-tests.json" if path is None else p.stem + "-tests.json"))
        self.test: dict | None = None                                     # the one the receiver is tuned for
        self._meter: measure.LevelMeter | None = None
        self._take: measure.Take | None = None
        self._result: asyncio.Future | None = None
        self._demo_db = 0.0
        self._peaks: collections.deque = collections.deque(maxlen=100)
        self._pool: ThreadPoolExecutor | None = None
        self._pending = 0

    def make_instance(self, n: int):
        raise NotImplementedError("the antennas page needs no receiver, one is enough")

    # ------------------------------------------------------------ receiver, only while a field test is open
    async def activate(self, **_ignored) -> None:
        t = self.test
        if t is not None:
            self.hw["center_hz"], self.hw["gain"] = t["freq_hz"] + self.OFFSET, t["gain"]
            await super().activate()

    async def deactivate(self) -> None:
        self._end(DeviceError("the receiver was stopped or taken by another application"))
        await super().deactivate()

    def share_need(self, slot):
        return None                                                       # another app could change the gain in the middle of a test

    async def set_hardware(self, **msg) -> None:
        raise ValueError("the receiver follows the settings of the test")

    async def _retune(self, t: dict) -> None:
        if self._running:
            await super().set_hardware(center_hz=t["freq_hz"] + self.OFFSET, gain=t["gain"])

    def configure(self, center_hz: float, fs: float) -> None:
        self._meter = measure.LevelMeter(fs, self.test["freq_hz"] - center_hz, self.test["bw_hz"]) if self.test else None
        self._peaks.clear()

    def process(self, iq):
        if self._meter is None:
            return []
        if getattr(self.device, "kind", None) == "synthetic":
            iq = iq * np.float32(10 ** (self._demo_db / 20))
        take = self._take
        if take is not None and not take.started:                         # the noise of the position before says nothing about this one
            take.started = True
            self._meter.noises.clear()
        blocks = self._meter.process(iq)
        if not blocks:
            return []
        peak = 20 * math.log10(max(float(np.abs(iq.real).max()), float(np.abs(iq.imag).max()), 1e-6))
        self._peaks.append(peak)
        if take is not None:
            take.feed(blocks)
            if take.result is not None:
                self._take = None
                self._loop.call_soon_threadsafe(self._end, take.result)
        p, n = max(b[0] for b in blocks), blocks[-1][1]                   # the strongest 5 ms, so that short bursts are seen too
        s = p - n
        return [{"type": "level", "db": round(measure._db(s), 1) if s > n else None, "noise_db": round(measure._db(n), 1),
                 "snr_db": round(measure._db(s) - measure._db(n), 1) if s > n else None, "peak_dbfs": round(peak, 1),
                 "clipped": any(b[2] for b in blocks), "progress": round(take.progress(), 2) if take is not None else None}]

    def _end(self, outcome) -> None:
        f, self._result, self._take = self._result, None, None
        if f is not None and not f.done():
            f.set_exception(outcome) if isinstance(outcome, Exception) else f.set_result(outcome)

    def extra_state(self) -> dict:
        return {"test": self.test["id"] if self.test else None}

    async def shutdown(self) -> None:
        await super().shutdown()
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def status(self) -> dict:
        return {"running": self._running}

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
        r.add_get("/ws", self._ws)
        r.add_get("/api/tests", self._tests)
        r.add_post("/api/tests", self._test_add)
        r.add_post("/api/tests/cancel", self._cancel)
        r.add_post("/api/tests/close", self._close)
        r.add_get("/api/tests/{id}", self._test_get)
        r.add_put("/api/tests/{id}", self._test_update)
        r.add_delete("/api/tests/{id}", self._test_delete)
        r.add_get("/api/tests/{id}/csv", self._csv)
        r.add_post("/api/tests/{id}/open", self._open)
        r.add_post("/api/tests/{id}/autogain", self._autogain)
        r.add_post("/api/tests/{id}/runs", self._run_add)
        r.add_put("/api/tests/{id}/runs/{run}", self._run_update)
        r.add_delete("/api/tests/{id}/runs/{run}", self._run_delete)
        r.add_post("/api/tests/{id}/runs/{run}/measure", self._measure)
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

    # ------------------------------------------------------------ field test
    def _answer(self, t: dict, status: int = 200):
        return web.json_response(measure.results(t), status=status)

    async def _tests(self, request):
        return web.json_response({"tests": self.tests.list(), "problem": self.tests.problem, "defaults": measure.DEFAULTS,
                                  "positions": measure.POSITIONS, "open": self.test["id"] if self.test else None})

    async def _test_add(self, request):
        return self._answer(self.tests.add(await _object(request)), 201)

    async def _test_get(self, request):
        return self._answer(self.tests.get(request.match_info["id"]))

    async def _test_update(self, request):
        b = await _object(request)
        if self._result is not None:
            return _error("a measurement is running", 409)
        t = self.tests.update(request.match_info["id"], b)
        if t is self.test and {"freq_hz", "bw_hz", "gain"} & set(b):
            await self._retune(t)
        return self._answer(t)

    async def _test_delete(self, request):
        t = self.tests.get(request.match_info["id"])
        if t is self.test:
            await self._shut()
        self.tests.remove(t["id"])
        return web.json_response({"removed": t["id"]})

    async def _csv(self, request):
        return web.Response(text=measure.to_csv(self.tests.get(request.match_info["id"])), content_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="antenna-test.csv"'})

    async def _shut(self) -> None:
        self.test = None
        await self.deactivate()
        self.error = None

    async def _open(self, request):
        t = self.tests.get(request.match_info["id"])
        if t is not self.test:
            await self._shut()
            self.test, self._demo_db = t, 0.0
        await self.activate()
        if not self.clients:                                              # nobody watches yet: do not keep the receiver for ever
            self._schedule_idle()
        return self._answer(t)

    async def _close(self, request):
        await self._shut()
        return web.json_response({"closed": True})

    async def _autogain(self, request):
        """Strongest peak of the last seconds -> about -15 dBFS: margin for a better antenna and for the 8 bits below."""
        t = self.tests.get(request.match_info["id"])
        if t is not self.test or not self._running:
            raise DeviceError("the receiver is not running")
        if self._result is not None:
            return _error("a measurement is running", 409)
        for _ in range(20):                                               # just retuned: wait for a second of signal
            if len(self._peaks) >= 5 or not self._running:
                break
            await asyncio.sleep(0.1)
        if not self._peaks:
            raise DeviceError("no signal from the receiver yet, try again")
        self.tests.update(t["id"], {"gain": float(min(49, max(0, round(t["gain"] - 15 - max(self._peaks)))))})
        await self._retune(t)
        return self._answer(t)

    async def _run_add(self, request):
        r = self.tests.add_run(request.match_info["id"], await _object(request), self.catalogue.get)
        return web.json_response({"run": r["id"], "test": measure.results(self.tests.get(request.match_info["id"]))}, status=201)

    async def _run_update(self, request):
        self.tests.update_run(request.match_info["id"], request.match_info["run"], await _object(request))
        return await self._test_get(request)

    async def _run_delete(self, request):
        self.tests.remove_run(request.match_info["id"], request.match_info["run"])
        return await self._test_get(request)

    async def _measure(self, request):
        id, rid = request.match_info["id"], request.match_info["run"]
        t, run, i = self.tests.get(id), self.tests.run(id, rid), (await _object(request)).get("position")
        if i != "check" and (isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < t["positions"]):
            raise ValueError(f"position must be between 0 and {t['positions'] - 1}, or \"check\"")
        if self._result is not None:
            return _error("a measurement is already running", 409)
        if t is not self.test or not self._running:
            raise DeviceError("the receiver is not running for this test: open it first")
        self._demo_db = measure.demo_gain_db(run, measure.angle_of(t, 0 if i == "check" else i))
        f = self._result = asyncio.get_running_loop().create_future()
        self._take = measure.Take(t["mode"])
        point = await f
        self.tests.record(id, rid, i, {**point, "t": round(time.time(), 1)})
        return self._answer(t)

    async def _cancel(self, request):
        self._end(DeviceError("cancelled"))
        return web.json_response({"cancelled": True})
