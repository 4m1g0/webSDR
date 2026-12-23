"""ADS-B app: 1090 MHz Mode S receiver (DF11/17/18/4/5/20/21) with an aircraft table, CPR positions and a map UI.

Sample rate: 2.0 MS/s (one microsecond = exactly two samples; see demod.py).  Gain: manual (default 40 dB) or auto.

Protocol on ``GET /ws``.
Server -> client JSON:
  ``state``    {hardware{center_hz,sample_rate,gain,ppm,kind,name}, home:[lat,lon]|null, stats{aircraft,with_position,
               msg_per_s,positions_per_min,max_range_km,max_range_icao,messages,cpr_global,cpr_local,cpr_rejected,
               df{"17":n,..},crc_corrected,preambles_good,preambles_bad,candidates,cpu_load,noise_dbfs},
               range{bins:[km per 5 deg of bearing]}, trail_len, fix_bits, raw, filter, clients, error}   ~1/s and on change
  ``aircraft`` {aircraft:[{hex,flight,squawk,category,alt_baro,gs,track,baro_rate,lat,lon,seen,seen_pos,messages,rssi,
               distance_km,bearing,emergency,surface,trail:[[lat,lon]..],alt_hist:[ft..]}], now}   ~1/s (per-client filter)
  ``alert``    {kind:"emergency", hex, flight, squawk, reason}          ``message`` {raw, df, icao, t}  (only with raw=true)
  ``error``    {message}
Client -> server JSON: ``hardware`` {gain:number|null, ppm:int}; ``home`` {lat,lon} (or null/null); ``filter`` {min_alt?,
  max_alt?, callsign?, only_positions?}; ``trails`` {length:0..500}; ``fix`` {bits:0|1|2}; ``raw`` {enabled}; ``clear``.
HTTP: ``/api/aircraft.json`` (dump1090 field names), ``/api/aircraft.csv``, ``/api/stats``, ``/api/status``.
"""
from __future__ import annotations

import asyncio
import collections
import csv
import io
import json
import logging
import threading
import time
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web

from ...device import DeviceError
from ..base import SdrApp
from .demod import FS, ModeSReceiver
from .tracker import BEARING_BINS, Tracker

log = logging.getLogger("websdr.adsb")

STATIC_DIR = Path(__file__).parent / "static"
FREQ_HZ = 1090e6
IDLE_SECONDS = 60.0
CHUNK = 131072                        # ~65 ms at 2 MS/s
TICK = 0.5
RAW_PER_TICK = 10
CSV_FIELDS = ["hex", "flight", "squawk", "category", "alt_baro", "gs", "track", "baro_rate", "lat", "lon", "distance_km",
              "bearing", "rssi", "messages", "seen"]


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, np.generic):
        o = o.item()
    if isinstance(o, float) and (o != o or o in (float("inf"), float("-inf"))):
        return None
    return o


def _dumps(o) -> str:
    return json.dumps(_clean(o))


class Client:
    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws = ws
        self.q: collections.deque = collections.deque(maxlen=400)
        self.wake = asyncio.Event()
        self.task: asyncio.Task | None = None
        self.raw = False
        self.filter: dict = {}

    def send(self, txt: str) -> None:
        self.q.append(txt)
        self.wake.set()


class AdsbApp(SdrApp):
    id = "adsb"
    title = "ADS-B"
    icon = "✈️"
    description = "Live aircraft at 1090 MHz (Mode S)"

    def __init__(self, manager, **opts) -> None:
        super().__init__(manager, **opts)
        self.hw = {"sample_rate": FS, "gain": 40.0, "ppm": 0}
        self.clients: set[Client] = set()
        self.device = None
        self.error: str | None = None
        self.tracker = Tracker()
        self.rx = ModeSReceiver(fix_bits=1)
        self.fix_bits = 1
        self.lock = threading.Lock()
        self._raw: collections.deque = collections.deque(maxlen=200)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._running = False
        self._act_lock: asyncio.Lock | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ticker: asyncio.Task | None = None
        self._noise_db: float | None = None
        self._tick_n = 0

    # ------------------------------------------------------------------ lifecycle
    async def activate(self, **cfg) -> None:
        self._loop = asyncio.get_running_loop()
        if self._act_lock is None:
            self._act_lock = asyncio.Lock()
        async with self._act_lock:
            self._cancel_idle()
            if self._running:
                return
            if "gain" in cfg:
                self.hw["gain"] = None if cfg["gain"] is None else float(cfg["gain"])
            if cfg.get("ppm") is not None:
                self.hw["ppm"] = int(cfg["ppm"])
            await self.manager.acquire(self, freq_hz=FREQ_HZ)
            dev = self.manager.new_device()
            hw = dict(self.hw)
            try:
                await self._loop.run_in_executor(None, lambda: dev.open(FREQ_HZ, hw["sample_rate"], hw["gain"], hw["ppm"]))
            except Exception as e:
                self.error = str(e) or type(e).__name__
                try:
                    dev.close()
                finally:
                    await self.manager.release(self)
                raise DeviceError(self.error) from e
            self.error = None
            self.device = dev
            self.rx = ModeSReceiver(fix_bits=self.fix_bits)
            self._stop = threading.Event()
            self._running = True
            self._thread = threading.Thread(target=self._reader, args=(dev, self._stop, self.rx), name="adsb-reader", daemon=True)
            self._thread.start()
            if self._ticker is None or self._ticker.done():
                self._ticker = asyncio.ensure_future(self._tick_loop())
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
        if self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None
        await self.manager.release(self)
        if self.clients and not self.error:
            self.error = "The dongle is being used by another application"
        self._broadcast_state()

    def share_need(self, slot):
        return FREQ_HZ, self.hw["sample_rate"], None

    def status(self) -> dict:
        with self.lock:
            st = self.tracker.stats()
        return {"running": self._running, "clients": len(self.clients), "error": self.error, "aircraft": st["aircraft"],
                "msg_per_s": st["msg_per_s"], "home": self.tracker.home}

    def demo_install(self, device) -> None:
        from .synth import AdsbDemo
        demo = AdsbDemo()
        device.extra_signals.append(lambda center, fs, idx: demo.render(center, fs, idx))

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

    # ------------------------------------------------------------------ reader thread
    def _reader(self, dev, stop: threading.Event, rx: ModeSReceiver) -> None:
        loop = self._loop
        try:
            while not stop.is_set():
                iq = dev.read(CHUNK)
                frames = rx.process(iq)
                self._noise_db = 20.0 * np.log10(max(rx.demod.noise, 1e-7))
                if frames:
                    with self.lock:
                        for f in frames:
                            self.tracker.ingest(f, f["t"])
                    for f in frames:
                        self._raw.append({"type": "message", "raw": f["raw"], "df": f["df"], "icao": f["icao"], "t": round(f["t"], 2)})
        except Exception as e:
            if not stop.is_set():
                log.warning("adsb reader stopped: %s", e, exc_info=True)
                loop.call_soon_threadsafe(self._on_reader_error, dev, str(e) or type(e).__name__)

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

    # ------------------------------------------------------------------ periodic broadcast
    async def _tick_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(TICK)
                self._tick_n += 1
                now = time.time()
                with self.lock:
                    emerg, self.tracker.emergencies = self.tracker.emergencies, []
                for e in emerg:
                    self._broadcast(_dumps({"type": "alert", "kind": "emergency", **e}))
                raw = [self._raw.popleft() for _ in range(min(len(self._raw), RAW_PER_TICK))]
                self._raw.clear()
                if raw:
                    txt = [_dumps(m) for m in raw]
                    for c in list(self.clients):
                        if c.raw:
                            for t in txt:
                                c.send(t)
                if self._tick_n % 2 == 0 and self.clients:
                    with self.lock:
                        snap = self.tracker.snapshot(now)
                    for c in list(self.clients):
                        c.send(_dumps({"type": "aircraft", "now": round(now, 1), "aircraft": self._apply_filter(snap, c.filter)}))
                    self._broadcast_state()
        except asyncio.CancelledError:
            pass

    @staticmethod
    def _apply_filter(snap: list[dict], f: dict) -> list[dict]:
        if not f:
            return snap
        out = []
        lo, hi, cs = f.get("min_alt"), f.get("max_alt"), (f.get("callsign") or "").strip().upper()
        for a in snap:
            alt = a.get("alt_baro")
            if lo is not None and (alt is None or alt < lo):
                continue
            if hi is not None and (alt is None or alt > hi):
                continue
            if cs and cs not in (a.get("flight") or "").upper() and cs not in a["hex"].upper():
                continue
            if f.get("only_positions") and a.get("lat") is None:
                continue
            out.append(a)
        return out

    # ------------------------------------------------------------------ state
    def _state(self, c: Client | None = None) -> dict:
        dev = self.device
        with self.lock:
            st = self.tracker.stats()
            rb = [round(x, 1) for x in self.tracker.range_bins]
            home = self.tracker.home
            tl = self.tracker.trail_len
        rs = self.rx.stats
        st.update({"df": {str(k): v for k, v in sorted(rs["df"].items())}, "crc_corrected": rs["corrected"],
                   "preambles_good": rs["good"], "preambles_bad": rs["bad"], "candidates": rs["candidates"],
                   "cpu_load": round(self.rx.cpu_fraction(), 3), "noise_dbfs": self._noise_db})
        return {"type": "state",
                "hardware": {"center_hz": FREQ_HZ, "sample_rate": self.hw["sample_rate"], "gain": self.hw["gain"],
                             "ppm": self.hw["ppm"], "kind": getattr(dev, "kind", None) or "none", "name": getattr(dev, "name", None) or ""},
                "home": list(home) if home else None, "stats": st, "range": {"bins": rb, "step_deg": 360 / BEARING_BINS},
                "trail_len": tl, "fix_bits": self.fix_bits, "raw": bool(c.raw) if c else False,
                "filter": c.filter if c else {}, "clients": len(self.clients), "error": self.error}

    def _broadcast_state(self) -> None:
        for c in list(self.clients):
            c.send(_dumps(self._state(c)))

    def _broadcast(self, txt: str) -> None:
        for c in list(self.clients):
            c.send(txt)

    # ------------------------------------------------------------------ http / ws
    def subapp(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._index)
        app.router.add_get("/ws", self._ws)
        app.router.add_get("/api/status", self._api_status)
        app.router.add_get("/api/stats", self._api_stats)
        app.router.add_get("/api/aircraft.json", self._api_aircraft)
        app.router.add_get("/api/aircraft.csv", self._api_csv)
        if STATIC_DIR.is_dir():
            app.router.add_static("/static/", STATIC_DIR, follow_symlinks=False)
        return app

    async def _index(self, request: web.Request):
        f = STATIC_DIR / "index.html"
        if not f.exists():
            return web.Response(status=503, text="UI files are missing (websdr/apps/adsb/static/index.html)")
        return web.FileResponse(f, headers={"Cache-Control": "no-cache"})

    async def _api_status(self, request):
        return web.json_response(_clean(self.status()))

    async def _api_stats(self, request):
        return web.json_response(_clean(self._state()["stats"]))

    def _dump1090(self, now: float) -> list[dict]:
        with self.lock:
            snap = self.tracker.snapshot(now, with_trails=False)
        out = []
        for a in snap:
            d = {k: v for k, v in a.items() if v is not None and k not in ("surface", "emergency")}
            if "alt_baro" not in d and a.get("surface"):
                d["alt_baro"] = "ground"
            out.append(d)
        return out

    async def _api_aircraft(self, request):
        now = time.time()
        with self.lock:
            msgs = self.tracker.messages
        return web.json_response(_clean({"now": round(now, 1), "messages": msgs, "aircraft": self._dump1090(now)}))

    async def _api_csv(self, request):
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(CSV_FIELDS)
        for a in self._dump1090(time.time()):
            w.writerow([a.get(k, "") for k in CSV_FIELDS])
        return web.Response(text=out.getvalue(), content_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="aircraft.csv"'})

    async def _sender(self, c: Client) -> None:
        try:
            while True:
                await c.wake.wait()
                c.wake.clear()
                while c.q:
                    await c.ws.send_str(c.q.popleft())
        except (ConnectionResetError, RuntimeError, asyncio.CancelledError):
            pass

    async def _ws(self, request: web.Request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 16)
        await ws.prepare(request)
        self._loop = asyncio.get_running_loop()
        c = Client(ws)
        self.clients.add(c)
        self._cancel_idle()
        c.task = asyncio.ensure_future(self._sender(c))
        try:
            c.send(_dumps(self._state(c)))
            try:
                await self.activate()
            except (DeviceError, ValueError, OSError) as e:
                self.error = self.error or str(e)
            self._broadcast_state()
            async for m in ws:
                if m.type != WSMsgType.TEXT:
                    continue
                try:
                    await self._command(c, json.loads(m.data))
                except (ValueError, TypeError, KeyError, DeviceError, OSError) as e:
                    c.send(json.dumps({"type": "error", "message": str(e)}))
        finally:
            self.clients.discard(c)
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
        loop = asyncio.get_running_loop()
        if kind == "hardware":
            dev = self.device
            if "gain" in msg:
                g = None if msg["gain"] is None else float(msg["gain"])
                if g is not None and not 0 <= g <= 60:
                    raise ValueError("gain must be 0..60 dB or null (auto)")
                self.hw["gain"] = g
                if dev is not None:
                    await loop.run_in_executor(None, dev.set_gain, g)
            if msg.get("ppm") is not None:
                self.hw["ppm"] = int(msg["ppm"])
                if dev is not None:
                    await loop.run_in_executor(None, dev.set_ppm, self.hw["ppm"])
            self._broadcast_state()
        elif kind == "home":
            lat, lon = msg.get("lat"), msg.get("lon")
            if lat is None or lon is None:
                home = None
            else:
                lat, lon = float(lat), float(lon)
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError("invalid position")
                home = (lat, lon)
            with self.lock:
                self.tracker.set_home(home)
            self._broadcast_state()
        elif kind == "filter":
            f = {}
            for k in ("min_alt", "max_alt"):
                if msg.get(k) is not None:
                    f[k] = float(msg[k])
            if msg.get("callsign"):
                f["callsign"] = str(msg["callsign"])[:12]
            if msg.get("only_positions"):
                f["only_positions"] = True
            c.filter = f
            c.send(_dumps(self._state(c)))
        elif kind == "trails":
            with self.lock:
                self.tracker.set_trail_len(int(msg.get("length", 60)))
            self._broadcast_state()
        elif kind == "fix":
            b = int(msg.get("bits", 1))
            if b not in (0, 1, 2):
                raise ValueError("fix bits must be 0, 1 or 2")
            self.fix_bits = b
            self.rx.fix_bits = b
            self._broadcast_state()
        elif kind == "raw":
            c.raw = bool(msg.get("enabled"))
            c.send(_dumps(self._state(c)))
        elif kind == "clear":
            with self.lock:
                self.tracker.reset()
            self._broadcast_state()
        else:
            raise ValueError(f"unknown message type {kind!r}")

    async def shutdown(self) -> None:
        for c in list(self.clients):
            await c.ws.close()
        await self.deactivate()
