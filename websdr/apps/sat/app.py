"""Satellites app: pass prediction, Doppler-tracked reception and SSTV / NOAA APT / Meteor LRPT decoding.

The app holds **no receiver while idle**: a reception (manual "Listen now" or the pass scheduler) acquires one from the
pool, tunes it, retunes for Doppler, feeds a decoder and releases it at the end of the pass.  The observer's position is
only kept in memory (the browser stores it in localStorage and sends it to this server on connect).

Protocol on ``GET /ws``
  Server -> client JSON:
    ``state``   {clock:{now,speed,demo}, receiver:{running, error, decoder, label, freq_hz, target_hz, doppler_hz, az, el,
                level_db, status, started, stop_at, auto}, tle:{...CelesTrak cache info...}, observer:bool,
                config:{min_el, auto:{...}}, sats:[catalogue + overrides], decoders:{name:bool}, modes:[SSTV modes]}
    ``passes``  {passes:[...], computed, error}
    ``GET api/tracks?minutes=100``  {now, tracks:[{catnr, label, points:[[lat, lon, visible, t],...]}]}  ground tracks (past 10 min + next N min)
    ``live``    {t, sats:[{catnr, az, el, range_km, lat, lon, alt_km}], sel:{catnr, doppler_hz, freq_hz}|null}
    ``detail``  {key, sky:[[az, el]...], track:[[lat, lon]...], doppler:[[t, hz]...], sat:{...}}
    ``image_start`` {mode, width, height}   ``image_done`` {entry}   ``gallery`` {entries}   ``error`` {message}
  Server -> client binary: ``'R'`` rows [u8 'R'][u16 y0][u16 w][u8 n][n*w*3 RGB], ``'P'`` PNG snapshot of the live image.
  Client -> server JSON: ``config`` {observer:{lat,lon,alt}|null, sats:{catnr:{enabled,freq_hz,decoder}}, min_el, auto:{...}},
    ``select`` {key}, ``start`` {catnr?, freq_hz?, decoder, mode?, pass_key?}, ``stop``, ``tle_refresh``, ``tle_text`` {text},
    ``sstv_mode`` {mode}.
HTTP: ``/api/state``, ``/api/passes``, ``POST /api/config``, ``POST /api/start``, ``POST /api/stop``, ``/api/tle`` (GET info,
  POST text), ``POST /api/tle/refresh``, ``/api/gallery`` (GET list), ``/api/gallery/{file}``, ``DELETE /api/gallery/{id}``,
  ``/api/recordings/{file}``.
"""
from __future__ import annotations

import asyncio
import base64
import collections
import json
import logging
import os
import struct
import time
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web

from ... import rates
from ...device import DeviceError
from ..base import SdrApp
from . import decoders as decoder_mod
from .catalog import BY_CATNR, SATELLITES, STATUS_TEXT, antenna_note
from .gallery import Gallery
from .orbit import (DEG, Observer, OrbitError, Pass, Satellite, doppler_hz, predict_passes, sky_track)
from .png import encode_png
from .session import IqWriter, Session, WavWriter
from .sstv import MODES as SSTV_MODES
from .tle import TleStore

log = logging.getLogger("websdr.sat")

STATIC_DIR = Path(__file__).parent / "static"
PASS_HOURS = 48
LIST_MIN_EL = 5.0
LEAD_S = 25.0                       # start tuning this long before AOS
TAIL_S = 10.0
LIVE_PERIOD = 1.0
RECOMPUTE_S = 600.0
MAX_CANVAS_H = 2600
_ROWS_HDR = struct.Struct("<BHHB")
DEMO_SPEED_DEFAULT = 30.0
DEMO_TAPE = 3


DEMO_OBSERVER = (40.4168, -3.7038, 650.0)      # neutral position used by --demo until the user sets one


class Clock:
    """Wall clock, optionally accelerated (demo)."""

    def __init__(self, speed: float = 1.0) -> None:
        self.speed = float(speed)
        self.t0v, self.t0r = time.time(), time.monotonic()

    def now(self) -> float:
        return self.t0v + (time.monotonic() - self.t0r) * self.speed


class Client:
    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws = ws
        self.ctl: collections.deque = collections.deque()
        self.frames: collections.deque = collections.deque(maxlen=400)
        self.wake = asyncio.Event()
        self.task: asyncio.Task | None = None


def _jsonable(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


class SatApp(SdrApp):
    id = "sat"
    title = "Satellites"
    icon = "🛰️"
    description = "Weather (Meteor LRPT, NOAA APT) and amateur (ISS SSTV) satellite passes with Doppler tracking and image decoding"

    def __init__(self, manager, demo: bool = False, store: TleStore | None = None, gallery: Gallery | None = None,
                 clock: Clock | None = None, demo_speed: float | None = None, **opts) -> None:
        super().__init__(manager, **opts)
        self.demo = bool(demo)
        if demo_speed is None:
            demo_speed = float(os.environ.get("WEBSDR_SAT_DEMO_SPEED", DEMO_SPEED_DEFAULT))
        self.clock = clock or Clock(demo_speed if demo else 1.0)
        self.store = store or TleStore(fetcher=self._offline if demo else None)
        self.gallery = gallery or Gallery()
        self.observer: Observer | None = None
        self.min_el = 10.0
        self.auto = {"armed": False, "min_el": 25.0, "record_audio": True, "record_iq": False, "preempt": True}
        self.overrides: dict[int, dict] = {}
        self.demo_els: dict[int, object] = {}
        self.demo_sats: list[dict] = []
        self.clients: set[Client] = set()
        self.passes: list[dict] = []
        self._passes_t = 0.0
        self._passes_err: str | None = None
        self._dirty = True
        self._sat_cache: dict[tuple, Satellite] = {}
        self.session: Session | None = None
        self.session_ctx: dict | None = None
        self._slot = None
        self._starting = False
        self.error: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._done: dict[int, list[float]] = {}                 # catnr -> tca of passes already handled
        self._canvas: np.ndarray | None = None
        self._canvas_meta: dict | None = None
        self._demo_tx = None
        self._demo_until = 0.0
        self._tle_busy = False
        self._last_live = 0.0
        self._sstv_mode: str | None = None
        self._start_lock: asyncio.Lock | None = None

    # ------------------------------------------------------------------ SdrApp interface
    def make_instance(self, n: int):
        raise NotImplementedError("the satellite app has a single instance")

    async def activate(self, **_cfg) -> None:
        """No hardware is taken here: receivers are acquired per reception."""
        self._loop = asyncio.get_running_loop()
        self._demo_refresh()
        self._ensure_task()

    def _demo_refresh(self, margin: float = 60.0) -> None:
        """Demo mode: make sure synthetic passes are about to happen (a default position and the scheduler armed on first use)."""
        if not self.demo or self.session is not None:
            return
        if self.demo_sats and self.clock.now() < self._demo_until - margin:
            return
        if self.observer is None:
            self.observer = Observer(*DEMO_OBSERVER)
            self.auto.update(armed=True, min_el=5.0)
        self.demo_els.clear()
        self.demo_sats.clear()
        self._done.clear()
        if self._demo_tx is not None:
            self._demo_tx.txs.clear()
        self._demo_until = 0.0
        self._setup_demo()

    async def deactivate(self) -> None:
        """Stop a running reception and give the receiver back (also called when the pool preempts this app)."""
        await self._stop_session(reason="receiver released")

    def status(self) -> dict:
        s = self.session
        return {"running": bool(s) or bool(self.auto["armed"]), "reception": bool(s), "armed": bool(self.auto["armed"]),
                "error": self.error, "passes": len(self.passes), "clients": len(self.clients)}

    def demo_install(self, device) -> None:
        from .synth import SatDemo
        if self._demo_tx is None:
            self._demo_tx = SatDemo()
        device.extra_signals.append(lambda c, fs, idx: self._demo_tx.render(c, fs, idx))

    async def shutdown(self) -> None:
        if self._task:
            self._task.cancel()
        for c in list(self.clients):
            await c.ws.close()
        await self._stop_session(reason="shutdown")

    # ------------------------------------------------------------------ catalogue / config
    @staticmethod
    def _offline(url: str, timeout: float) -> bytes:
        raise OSError("network access is disabled in demo mode")

    def catalogue(self) -> list[dict]:
        out = []
        for s in SATELLITES + self.demo_sats:
            o = self.overrides.get(s["catnr"], {})
            e = {**s, **{k: v for k, v in o.items() if k in ("enabled", "freq_hz", "decoder")}}
            e["status_text"] = STATUS_TEXT.get(s["status"], s["status"])
            e["decoder_available"] = decoder_mod.available().get(e["decoder"], False)
            out.append(e)
        return out

    def sat_cfg(self, catnr: int) -> dict | None:
        return next((s for s in self.catalogue() if s["catnr"] == catnr), None)

    def apply_config(self, msg: dict) -> None:
        if "observer" in msg:
            o = msg["observer"]
            if o is None:
                self.observer = None
            else:
                try:
                    lat, lon, alt = float(o["lat"]), float(o["lon"]), float(o.get("alt") or 0.0)
                except (KeyError, TypeError, ValueError):
                    raise ValueError("observer needs numeric lat and lon") from None
                if not (-90 <= lat <= 90 and -180 <= lon <= 180 and -500 <= alt <= 9000):
                    raise ValueError("observer out of range")
                new = Observer(lat, lon, alt)
                if self.observer is None or (self.observer.lat, self.observer.lon, self.observer.alt_m) != (lat, lon, alt):
                    self.observer = new
                    self.demo_els.clear()
                    if self.demo:
                        self.demo_sats.clear()
                        if self._demo_tx is not None:
                            self._demo_tx.txs.clear()
                    self._dirty = True
        for k, v in (msg.get("sats") or {}).items():
            catnr = int(k)
            if catnr not in {s["catnr"] for s in SATELLITES + self.demo_sats}:
                continue
            cur = self.overrides.setdefault(catnr, {})
            if "enabled" in v:
                cur["enabled"] = bool(v["enabled"])
            if "freq_hz" in v:
                f = float(v["freq_hz"])
                if not 100e6 <= f <= 2.2e9:
                    raise ValueError("frequency out of range")
                cur["freq_hz"] = f
            if "decoder" in v:
                if v["decoder"] not in decoder_mod.REGISTRY:
                    raise ValueError("unknown decoder")
                cur["decoder"] = v["decoder"]
            self._dirty = True
        if "min_el" in msg:
            self.min_el = max(0.0, min(80.0, float(msg["min_el"])))
            self._dirty = True
        a = msg.get("auto")
        if isinstance(a, dict):
            if "armed" in a:
                self.auto["armed"] = bool(a["armed"])
            if "min_el" in a:
                self.auto["min_el"] = max(0.0, min(85.0, float(a["min_el"])))
            for k in ("record_audio", "record_iq", "preempt"):
                if k in a:
                    self.auto[k] = bool(a[k])
        if self.demo and self.observer is not None and not self.demo_sats:
            self._setup_demo()
        self._ensure_task()
        self._broadcast_state()

    # ------------------------------------------------------------------ satellites / passes
    def _elements(self, catnr: int):
        return self.demo_els.get(catnr) or self.store.elements(catnr)

    def _satellite(self, catnr: int) -> Satellite | None:
        el = self._elements(catnr)
        if el is None:
            return None
        key = (catnr, el.epoch, el.bstar)
        sat = self._sat_cache.get(key)
        if sat is None:
            try:
                sat = Satellite(el)
            except OrbitError as e:
                log.warning("satellite %s unusable: %s", catnr, e)
                return None
            self._sat_cache = {k: v for k, v in self._sat_cache.items() if k[0] != catnr}
            self._sat_cache[key] = sat
        return sat

    def _compute_passes(self, obs: Observer, now: float, cats: list[dict]) -> tuple[list[dict], list[str]]:
        out, notes = [], []
        for c in cats:
            if not c["enabled"]:
                continue
            sat = self._satellite(c["catnr"])
            if sat is None:
                notes.append(f"{c['label']}: no orbital elements (update or paste a TLE)")
                continue
            el = sat.el
            age = (now - el.epoch) / 86400.0
            try:
                ps = predict_passes(sat, obs, now - 600.0, PASS_HOURS + 10.0 / 60.0, min_el=LIST_MIN_EL)
            except OrbitError as e:
                notes.append(f"{c['label']}: {e}")
                continue
            for p in ps:
                if p.los < now:
                    continue
                if c.get("demo") and abs(p.tca - c["demo_tca"]) > 1800.0:
                    continue                                   # the synthetic satellites have exactly one pass
                d = p.to_dict()
                d.update(key=f"{c['catnr']}-{int(p.tca)}", label=c["label"], freq_hz=c["freq_hz"], decoder=c["decoder"],
                         status=c["status"], status_text=c["status_text"], note=antenna_note(c["freq_hz"], p.max_el),
                         tle_age_days=round(age, 1), warn=("TLE is %.0f days old: pass times may be off" % age) if age > 7 else None)
                out.append(d)
        out.sort(key=lambda d: d["aos"])
        return out, notes

    async def _refresh_passes(self) -> None:
        obs, now = self.observer, self.clock.now()
        if obs is None:
            self.passes, self._passes_err = [], None
            self._dirty = False
            self._broadcast({"type": "passes", "passes": [], "computed": now, "error": None})
            return
        self._dirty = False
        cats = self.catalogue()
        loop = asyncio.get_running_loop()
        passes, notes = await loop.run_in_executor(None, self._compute_passes, obs, now, cats)
        self.passes, self._passes_t = passes, now
        self._passes_err = "; ".join(notes) or None
        self._mark_passes()
        self._broadcast({"type": "passes", "passes": self.passes, "computed": now, "error": self._passes_err})

    def _mark_passes(self) -> None:
        a = self.auto
        for p in self.passes:
            p["auto"] = bool(a["armed"] and p["max_el"] >= a["min_el"])
            p["viable"] = p["max_el"] >= self.min_el

    # ------------------------------------------------------------------ demo setup
    def _setup_demo(self) -> None:
        """Synthetic satellites whose passes over the configured observer happen within a minute or two."""
        from .synth import (DemoTx, apt_encode, apt_test_images, demo_elements, fm_modulate, sstv_encode, test_image)
        obs, now, clock = self.observer, self.clock.now(), self.clock
        specs = [
            (90001, "DEMO-SSTV", "Demo ISS (SSTV)", 145.8e6, "sstv", 480.0, 16000.0 * 2),
            (90002, "DEMO-APT", "Demo NOAA (APT)", 137.62e6, "apt", 1700.0, 40000.0 * 1.5),
        ]
        self._demo_tx_list = []
        for catnr, name, label, f, dec, dt, bw in specs:
            el = demo_elements(obs, now + dt, catnr, name)
            self.demo_els[catnr] = el
            sat = Satellite(el)
            ps = predict_passes(sat, obs, now + dt - 1500.0, 0.8, min_el=5.0)
            if not ps:
                continue
            p = ps[0]
            self.demo_sats.append({"catnr": catnr, "name": name, "label": label, "freq_hz": f, "freqs_hz": [f], "decoder": dec,
                                   "bw_hz": bw, "status": "demo", "group": None, "enabled": True,
                                   "note": "Synthetic satellite for --demo: the signal is generated, nothing is received.",
                                   "demo": True, "demo_tca": now + dt})
            if dec == "sstv":
                audio, rate, dev, start = sstv_encode(test_image(240, 320), "Robot36", 24000.0), 24000.0, 5000.0, p.aos + 40.0
            else:
                a, b = apt_test_images(300)
                audio, rate, dev, start = apt_encode(a, b), 20800.0, 12000.0, p.aos + 20.0
            tx = DemoTx(sat, obs, clock, f, audio, rate, DEMO_TAPE, dev, start, (p.aos - 120.0, p.los + 120.0))
            if self._demo_tx is None:
                from .synth import SatDemo
                self._demo_tx = SatDemo()
            self._demo_tx.txs.append(tx)
            self._demo_until = max(self._demo_until, p.los + 120.0)
        STATUS_TEXT.setdefault("demo", "synthetic demo satellite")
        self._dirty = True

    # ------------------------------------------------------------------ background task
    def _ensure_task(self) -> None:
        if self._task is None or self._task.done():
            self._loop = asyncio.get_running_loop()
            self._task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        try:
            while True:
                await asyncio.sleep(0.5)
                try:
                    await self._tick()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("satellite scheduler tick failed")
        except asyncio.CancelledError:
            pass

    async def _tick(self) -> None:
        now = self.clock.now()
        if self.demo and self.clients:
            self._demo_refresh(margin=0.0)
        # TLE refresh (polite: the store enforces the interval)
        if not self.demo and not self._tle_busy and (self.clients or self.auto["armed"]):
            targets = {c["catnr"]: c.get("group") for c in self.catalogue() if c["enabled"]}
            if targets and self.store.due(list(targets)):
                asyncio.ensure_future(self._tle_refresh(targets, force=False))
        if self.observer is not None and (self._dirty or now - self._passes_t > RECOMPUTE_S
                                          or (self.passes and self.passes[0]["los"] < now)):
            await self._refresh_passes()
        s = self.session
        if s is not None and self.session_ctx and now >= self.session_ctx["stop_at"]:
            await self._stop_session(reason="end of pass")
        elif s is None and self.auto["armed"] and not self._starting and self.observer is not None:
            for p in self.passes:
                if not p.get("auto") or p["los"] - 20.0 < now or p["aos"] - LEAD_S > now:
                    continue
                if any(abs(p["tca"] - t) < 1800.0 for t in self._done.get(p["catnr"], [])):
                    continue
                self._done.setdefault(p["catnr"], []).append(p["tca"])
                asyncio.ensure_future(self._auto_start(p))
                break
        if self.clients and now - self._last_live >= LIVE_PERIOD:
            self._last_live = now
            self._broadcast(self._live_msg(now))
            self._broadcast_state(light=True)

    async def _auto_start(self, p: dict) -> None:
        try:
            await self.start_session(catnr=p["catnr"], decoder=p["decoder"], pass_info=p, auto=True)
        except (DeviceError, ValueError, OSError) as e:
            self.error = f"scheduled pass {p['label']}: {e}"
            log.warning("scheduled pass could not start: %s", e)
            self._broadcast_state()

    # ------------------------------------------------------------------ live data
    def _live_msg(self, now: float) -> dict:
        sats = []
        for c in self.catalogue():
            if not c["enabled"]:
                continue
            sat = self._satellite(c["catnr"])
            if sat is None:
                continue
            try:
                lat, lon, alt = sat.subpoint(now)
                d = {"catnr": c["catnr"], "label": c["label"], "lat": round(lat, 3), "lon": round(((lon + 180) % 360) - 180, 3),
                     "alt_km": round(alt, 1)}
                if self.observer is not None:
                    az, el, rng, rr = sat.look(self.observer, now)
                    d.update(az=round(az, 1), el=round(el, 1), range_km=round(rng, 1),
                             doppler_hz=round(doppler_hz(c["freq_hz"], rr) - c["freq_hz"], 1), freq_hz=c["freq_hz"])
                sats.append(d)
            except OrbitError:
                continue
        return {"type": "live", "t": now, "sats": sats}

    def tracks(self, minutes: float = 100.0, past_minutes: float = 10.0, step: float = 30.0) -> dict:
        """Ground tracks of every enabled satellite: the last ``past_minutes`` and the next ``minutes`` of sub-satellite points,
        each ``[lat, lon, visible, t]`` (``visible`` = above the observer's horizon, only with an observer position)."""
        now, obs = self.clock.now(), self.observer
        minutes = min(max(float(minutes), 5.0), 360.0)
        out = []
        for c in self.catalogue():
            if not c["enabled"]:
                continue
            sat = self._satellite(c["catnr"])
            if sat is None:
                continue
            pts, t = [], now - past_minutes * 60.0
            try:
                while t <= now + minutes * 60.0 + 1e-6:
                    lat, lon, _ = sat.subpoint(t)
                    vis = 0
                    if obs is not None:
                        vis = 1 if sat.look(obs, t)[1] >= 0.0 else 0
                    pts.append([round(lat, 2), round(((lon + 180.0) % 360.0) - 180.0, 2), vis, int(t)])
                    t += step
            except OrbitError:
                continue
            out.append({"catnr": c["catnr"], "label": c["label"], "points": pts})
        return {"now": now, "tracks": out}

    def _recv_state(self) -> dict | None:
        s, ctx = self.session, self.session_ctx
        if s is None or ctx is None:
            return None
        st = dict(s.stats)
        return {"running": True, "decoder": s.decoder_name, "label": ctx["label"], "catnr": ctx.get("catnr"),
                "freq_hz": s.freq_hz, "target_hz": st.get("target_hz"), "doppler_hz": st.get("doppler_hz"),
                "az": st.get("az"), "el": st.get("el"), "range_km": st.get("range_km"), "level_db": st.get("level_db"),
                "status": st.get("status"), "started": ctx["started"], "stop_at": ctx["stop_at"], "auto": ctx["auto"],
                "retunes": s.retunes, "fs": s.fs, "device": getattr(s.dev, "name", ""), "mode": ctx.get("mode")}

    def _state(self) -> dict:
        return {"type": "state", "clock": {"now": self.clock.now(), "speed": self.clock.speed, "demo": self.demo},
                "receiver": self._recv_state() or {"running": False, "error": self.error},
                "error": self.error, "tle": self.store.info([c["catnr"] for c in self.catalogue()]),
                "observer": None if self.observer is None else
                {"lat": self.observer.lat, "lon": self.observer.lon, "alt": self.observer.alt_m},
                "config": {"min_el": self.min_el, "auto": dict(self.auto)}, "sats": self.catalogue(),
                "decoders": decoder_mod.available(), "modes": list(SSTV_MODES),
                "passes_error": self._passes_err}

    def _broadcast_state(self, light: bool = False) -> None:
        txt = json.dumps(self._state(), default=_jsonable)
        for c in list(self.clients):
            c.ctl.append(txt)
            c.wake.set()

    def _broadcast(self, obj: dict) -> None:
        txt = json.dumps(obj, default=_jsonable)
        for c in list(self.clients):
            c.ctl.append(txt)
            c.wake.set()

    def _broadcast_bytes(self, data: bytes) -> None:
        for c in list(self.clients):
            c.frames.append(data)
            c.wake.set()

    def pass_detail(self, key: str) -> dict | None:
        p = next((x for x in self.passes if x["key"] == key), None)
        if p is None or self.observer is None:
            return None
        sat = self._satellite(p["catnr"])
        if sat is None:
            return None
        sky = sky_track(sat, self.observer, p["aos"], p["los"], 48)
        track = sat.ground_track(p["aos"] - 600.0, p["los"] + 600.0, 20.0)
        dop = []
        for i in range(41):
            t = p["aos"] + (p["los"] - p["aos"]) * i / 40
            dop.append([round(t, 1), round(doppler_hz(p["freq_hz"], sat.look(self.observer, t)[3]) - p["freq_hz"], 1)])
        return {"type": "detail", "key": key, "pass": p, "sky": [[round(a, 1), round(e, 1)] for _, a, e in sky],
                "track": [[round(la, 3), round(lo, 3)] for _, la, lo in track], "doppler": dop,
                "footprint_km": round(sat.footprint_km(p["tca"]), 0)}

    # ------------------------------------------------------------------ TLE
    async def _tle_refresh(self, targets: dict, force: bool) -> dict:
        if self._tle_busy:
            return {"error": "an update is already running", "ok": [], "missing": [], "skipped": True}
        self._tle_busy = True
        try:
            res = await asyncio.get_running_loop().run_in_executor(None, lambda: self.store.refresh(targets, force=force))
        finally:
            self._tle_busy = False
        self._dirty = True
        self._broadcast_state()
        return res

    def _tle_targets(self) -> dict:
        return {c["catnr"]: c.get("group") for c in self.catalogue() if c["enabled"] and not c.get("demo")}

    async def tle_text(self, text: str) -> list:
        added = self.store.add_text(text)
        self._dirty = True
        self._broadcast_state()
        return added

    # ------------------------------------------------------------------ reception
    async def start_session(self, catnr: int | None = None, freq_hz: float | None = None, decoder: str | None = None,
                            pass_info: dict | None = None, auto: bool = False, mode: str | None = None) -> None:
        if self._start_lock is None:
            self._start_lock = asyncio.Lock()
        cat = self.sat_cfg(catnr) if catnr is not None else None
        if catnr is not None and cat is None:
            raise ValueError("unknown satellite")
        decoder = decoder or (cat or {}).get("decoder") or "sstv"
        if decoder not in decoder_mod.REGISTRY:
            raise ValueError(f"unknown decoder {decoder!r}")
        if not decoder_mod.available().get(decoder, False):
            raise ValueError(f"decoder {decoder!r} is not installed")
        freq = float(freq_hz if freq_hz is not None else (cat or {}).get("freq_hz") or 0.0)
        if not 100e6 <= freq <= 2.2e9:
            raise ValueError("frequency out of range")
        sat = self._satellite(catnr) if catnr is not None else None
        if catnr is not None and sat is None:
            raise ValueError(f"no orbital elements for {cat['label']}: update the TLEs first")
        if sat is not None and self.observer is None:
            raise ValueError("set the observer position first (Doppler tracking needs it)")
        async with self._start_lock:
            if self.session is not None or self._starting:
                raise ValueError("a reception is already running")
            self._starting = True
            try:
                await self._start_locked(cat, catnr, sat, freq, decoder, pass_info, auto, mode)
            finally:
                self._starting = False

    def share_need(self, slot):
        return getattr(self, "_need", None)

    async def _start_locked(self, cat, catnr, sat, freq, decoder, pass_info, auto, mode) -> None:
        loop = asyncio.get_running_loop()
        cls = decoder_mod.REGISTRY[decoder]
        fs = rates.pick(cls.preferred_rate, (1_024_000, cls.preferred_rate))
        now = self.clock.now()
        first = freq
        if sat is not None and self.observer is not None:
            first = doppler_hz(freq, sat.look(self.observer, now)[3])
        center = Session.initial_center(first, fs)
        self._need = (center, fs, 2 * abs(first - center) + 200e3)
        if (auto and not self.auto["preempt"] and not self.manager.free_slots(freq) and not self.manager.holds(self)
                and not any(self.manager.can_share(self, s) for s in self.manager.slots if not s.reserved and s.suits(freq))):
            raise DeviceError("no free receiver and preemption is disabled")
        tape = DEMO_TAPE if (cat or {}).get("demo") else 1
        opts = {}
        if decoder == "sstv":
            opts = {"mode": mode or self._sstv_mode, "bandwidth_hz": (cat or {}).get("bw_hz", 16000.0), "speed": tape}
        elif decoder == "apt":
            opts = {"bandwidth_hz": (cat or {}).get("bw_hz", 40000.0), "speed": tape}
        if tape > 1 and decoder in ("sstv", "apt"):
            opts["bandwidth_hz"] = 30000.0 if decoder == "sstv" else 60000.0
        await self.manager.acquire(self, freq_hz=freq)
        dev = self.manager.new_device()
        gain = None
        try:
            await loop.run_in_executor(None, lambda: dev.open(center, fs, gain, 0))
        except Exception as e:
            self.error = str(e) or type(e).__name__
            try:
                dev.close()
            finally:
                await self.manager.release(self)
            raise DeviceError(self.error) from e
        label = (cat or {}).get("label") or f"{freq / 1e6:.4f} MHz"
        started = now
        entry_id = self.gallery.new_id(started, label, decoder)
        wav = iqw = None
        recordings = []
        try:
            if self.auto["record_audio"] and getattr(cls, "audio", False):
                wav = WavWriter(self.gallery.rec_dir / f"{entry_id}.wav")
                recordings.append(f"{entry_id}.wav")
            if self.auto["record_iq"]:
                iqw = IqWriter(self.gallery.rec_dir / f"{entry_id}.cs16", fs)
                recordings.append(f"{entry_id}.cs16")
            ctx = {"label": label, "catnr": catnr, "decoder": decoder, "freq_hz": freq, "auto": auto, "started": started,
                   "stop_at": (pass_info["los"] + TAIL_S) if pass_info else started + 3600.0, "pass": pass_info,
                   "entry_id": entry_id, "recordings": recordings, "mode": mode or self._sstv_mode, "seq": 0,
                   "demo": bool((cat or {}).get("demo"))}
            sess = Session(dev, decoder, freq, fs, self.clock, lambda ev, _c=ctx: loop.call_soon_threadsafe(self._on_events, _c, ev),
                           lambda err, _c=ctx: loop.call_soon_threadsafe(self._on_session_end, _c, err), sat=sat,
                           observer=self.observer, decoder_opts=opts, wav=wav, iqw=iqw, label=label)
        except Exception as e:
            for w in (wav, iqw):
                if w:
                    w.close()
            try:
                dev.close()
            finally:
                await self.manager.release(self)
            self.error = str(e)
            raise
        self.error = None
        self.session, self.session_ctx = sess, ctx
        self._canvas, self._canvas_meta = None, None
        sess.start()
        self._broadcast_state()

    def _on_session_end(self, ctx: dict, err: str | None) -> None:
        if self.session is not None and self.session_ctx is ctx:        # ended by itself (device error)
            if err:
                self.error = f"{ctx['label']}: {err}"
            asyncio.ensure_future(self._stop_session(reason=err or "ended"))

    async def _stop_session(self, reason: str = "") -> None:
        s, ctx = self.session, self.session_ctx
        if s is None:
            return
        self.session = None
        loop = asyncio.get_running_loop()
        s.stop_evt.set()
        try:
            await loop.run_in_executor(None, s.dev.close)             # unblocks a read in progress
        except Exception:
            pass
        await loop.run_in_executor(None, s.stop)
        await asyncio.sleep(0.05)                                     # let the queued events (final image) run
        for t in list(getattr(self, "_save_tasks", [])):
            await asyncio.gather(t, return_exceptions=True)
        await self.manager.release(self)
        self.session_ctx = None
        self._broadcast({"type": "stopped", "reason": reason})
        self._broadcast_state()

    # ------------------------------------------------------------------ decoder events
    def _on_events(self, ctx: dict, events: list) -> None:
        for ev in events:
            d = ev.data
            if ev.kind == "image_start":
                w, h = d.get("width", 0), d.get("height") or 0
                self._canvas = np.full((max(h, 1), w, 3), 20, np.uint8)
                self._canvas_meta = {"mode": d.get("mode"), "width": w, "height": h or None}
                ctx["mode"] = d.get("mode")
                self._broadcast({"type": "image_start", **{k: v for k, v in d.items() if isinstance(v, (int, float, str, bool, type(None)))}})
            elif ev.kind == "rows":
                self._rows(d["y0"], d["rows"])
            elif ev.kind == "status":
                self._broadcast({"type": "decoder_status", **{k: v for k, v in d.items()}})
            elif ev.kind == "image":
                t = asyncio.ensure_future(self._save_image(ctx, d))
                if not hasattr(self, "_save_tasks"):
                    self._save_tasks = []
                self._save_tasks.append(t)
                t.add_done_callback(lambda tt: self._save_tasks.remove(tt) if tt in self._save_tasks else None)

    def _rows(self, y0: int, rows: np.ndarray) -> None:
        n, w = rows.shape[0], rows.shape[1]
        cv = self._canvas
        if cv is None or cv.shape[1] != w:
            cv = self._canvas = np.full((max(y0 + n, 1), w, 3), 20, np.uint8)
        if y0 + n > cv.shape[0] and cv.shape[0] < MAX_CANVAS_H:
            new = np.full((min(MAX_CANVAS_H, max(y0 + n, cv.shape[0] * 2)), w, 3), 20, np.uint8)
            new[:cv.shape[0]] = cv
            cv = self._canvas = new
        m = min(n, cv.shape[0] - y0)
        if m > 0:
            cv[y0:y0 + m] = rows[:m]
        for i in range(0, n, 255):
            part = rows[i:i + 255]
            self._broadcast_bytes(_ROWS_HDR.pack(ord("R"), min(65535, y0 + i), w, len(part)) + np.ascontiguousarray(part, np.uint8).tobytes())

    async def _save_image(self, ctx: dict, d: dict) -> None:
        img = d["image"]
        meta = {"time": self.clock.now(), "satellite": ctx["label"], "catnr": ctx.get("catnr"), "freq_hz": ctx["freq_hz"],
                "decoder": ctx["decoder"], "mode": d.get("mode"), "complete": bool(d.get("complete")), "auto": ctx["auto"],
                "demo": ctx["demo"], "recordings": ctx["recordings"], "decoder_meta": d.get("meta") or {}}
        p = ctx.get("pass")
        if p:
            meta["pass"] = {k: p[k] for k in ("aos", "tca", "los", "max_el", "aos_az", "los_az") if k in p}
        seq = ctx["seq"]
        ctx["seq"] += 1
        eid = ctx["entry_id"] if seq == 0 else f"{ctx['entry_id']}-{seq + 1}"
        loop = asyncio.get_running_loop()
        try:
            saved = await loop.run_in_executor(None, lambda: self.gallery.save(eid, img, meta, d.get("extra")))
        except (OSError, ValueError) as e:
            log.warning("could not save the image: %s", e)
            self._broadcast({"type": "error", "message": f"could not save the image: {e}"})
            return
        self._broadcast({"type": "image_done", "entry": saved})
        self._broadcast({"type": "gallery", "entries": self.gallery.list()})

    # ------------------------------------------------------------------ http / ws
    def subapp(self) -> web.Application:
        app = web.Application(client_max_size=4 << 20)
        r = app.router
        r.add_get("/", self._index)
        r.add_get("/ws", self._ws)
        r.add_get("/api/state", self._api_state)
        r.add_get("/api/passes", self._api_passes)
        r.add_get("/api/tracks", self._api_tracks)
        r.add_post("/api/config", self._api_config)
        r.add_post("/api/start", self._api_start)
        r.add_post("/api/stop", self._api_stop)
        r.add_get("/api/tle", self._api_tle)
        r.add_post("/api/tle", self._api_tle_post)
        r.add_post("/api/tle/refresh", self._api_tle_refresh)
        r.add_get("/api/gallery", self._api_gallery)
        r.add_get("/api/gallery/{name}", self._api_gallery_file)
        r.add_delete("/api/gallery/{id}", self._api_gallery_delete)
        r.add_get("/api/recordings/{name}", self._api_recording)
        if STATIC_DIR.is_dir():
            r.add_static("/static/", STATIC_DIR, follow_symlinks=False)
        app.on_startup.append(self._on_startup)
        app.on_cleanup.append(self._on_cleanup)
        return app

    async def _on_startup(self, _app) -> None:
        self._loop = asyncio.get_running_loop()
        self._ensure_task()

    async def _on_cleanup(self, _app) -> None:
        if self._task:
            self._task.cancel()

    async def _index(self, request: web.Request):
        f = STATIC_DIR / "index.html"
        if not f.exists():
            return web.Response(status=503, text="UI files are missing (websdr/apps/sat/static/index.html)")
        return web.FileResponse(f, headers={"Cache-Control": "no-cache"})

    @staticmethod
    def _err(e: Exception, status: int = 400):
        return web.json_response({"error": str(e)}, status=status)

    async def _body(self, request) -> dict:
        try:
            b = await request.json()
        except ValueError:
            raise ValueError("JSON body expected") from None
        if not isinstance(b, dict):
            raise ValueError("JSON object expected")
        return b

    async def _api_state(self, request):
        return web.json_response(self._state(), dumps=lambda o: json.dumps(o, default=_jsonable))

    async def _api_passes(self, request):
        if self._dirty:
            await self._refresh_passes()
        return web.json_response({"passes": self.passes, "computed": self._passes_t, "error": self._passes_err})

    async def _api_tracks(self, request):
        try:
            minutes = float(request.query.get("minutes", 100))
        except ValueError:
            minutes = 100.0
        loop = asyncio.get_running_loop()
        data = await loop.run_in_executor(None, lambda: self.tracks(minutes))
        return web.json_response(data)

    async def _api_config(self, request):
        try:
            self.apply_config(await self._body(request))
        except (ValueError, TypeError) as e:
            return self._err(e)
        if self._dirty and self.observer is not None:
            await self._refresh_passes()
        return web.json_response({"ok": True, "passes": len(self.passes)})

    async def _api_start(self, request):
        try:
            b = await self._body(request)
            await self.start_session(catnr=b.get("catnr"), freq_hz=b.get("freq_hz"), decoder=b.get("decoder"), mode=b.get("mode"))
        except (ValueError, TypeError) as e:
            return self._err(e)
        except (DeviceError, OSError) as e:
            return self._err(e, 503)
        return web.json_response({"ok": True})

    async def _api_stop(self, request):
        await self._stop_session(reason="stopped by the user")
        return web.json_response({"ok": True})

    async def _api_tle(self, request):
        return web.json_response(self.store.info([c["catnr"] for c in self.catalogue()]))

    async def _api_tle_post(self, request):
        try:
            text = (await request.read()).decode("utf-8", "replace")
            added = await self.tle_text(text)
        except (OrbitError, ValueError) as e:
            return self._err(e)
        return web.json_response({"added": [{"catnr": c, "name": n} for c, n in added]})

    async def _api_tle_refresh(self, request):
        res = await self._tle_refresh(self._tle_targets(), force=True)
        return web.json_response(res)

    async def _api_gallery(self, request):
        return web.json_response(self.gallery.list())

    async def _api_gallery_file(self, request):
        p = self.gallery.file(request.match_info["name"])
        if p is None or p.suffix not in (".png", ".json"):
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Cache-Control": "no-cache"})

    async def _api_gallery_delete(self, request):
        if not self.gallery.delete(request.match_info["id"]):
            raise web.HTTPNotFound()
        self._broadcast({"type": "gallery", "entries": self.gallery.list()})
        return web.json_response({"deleted": request.match_info["id"]})

    async def _api_recording(self, request):
        p = self.gallery.recording(request.match_info["name"])
        if p is None:
            raise web.HTTPNotFound()
        return web.FileResponse(p)

    async def _sender(self, c: Client) -> None:
        try:
            while True:
                await c.wake.wait()
                c.wake.clear()
                while c.ctl or c.frames:
                    if c.ctl:
                        await c.ws.send_str(c.ctl.popleft())
                    if c.frames:
                        await c.ws.send_bytes(c.frames.popleft())
        except (ConnectionResetError, RuntimeError, asyncio.CancelledError):
            pass

    async def _ws(self, request: web.Request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
        await ws.prepare(request)
        self._loop = asyncio.get_running_loop()
        if not self.clients:
            self._demo_refresh()
        self._ensure_task()
        c = Client(ws)
        self.clients.add(c)
        c.task = asyncio.ensure_future(self._sender(c))
        try:
            c.ctl.append(json.dumps(self._state(), default=_jsonable))
            c.ctl.append(json.dumps({"type": "gallery", "entries": self.gallery.list()}, default=_jsonable))
            c.ctl.append(json.dumps({"type": "passes", "passes": self.passes, "computed": self._passes_t, "error": self._passes_err}))
            if self._canvas is not None and self._canvas_meta:
                c.ctl.append(json.dumps({"type": "image_start", **self._canvas_meta}))
                c.frames.append(b"P" + encode_png(self._canvas))
            c.wake.set()
            async for m in ws:
                if m.type != WSMsgType.TEXT:
                    continue
                try:
                    await self._command(c, json.loads(m.data))
                except (ValueError, TypeError, KeyError, OrbitError, DeviceError, OSError) as e:
                    c.ctl.append(json.dumps({"type": "error", "message": str(e)}))
                    c.wake.set()
        finally:
            self.clients.discard(c)
            if c.task:
                c.task.cancel()
        return ws

    async def _command(self, c: Client, msg: dict) -> None:
        if not isinstance(msg, dict):
            raise ValueError("JSON object expected")
        kind = msg.get("type")
        if kind == "config":
            self.apply_config(msg)
            if self.observer is not None and self._dirty:
                await self._refresh_passes()
        elif kind == "select":
            d = self.pass_detail(str(msg.get("key")))
            if d:
                c.ctl.append(json.dumps(d, default=_jsonable))
                c.wake.set()
        elif kind == "start":
            await self.start_session(catnr=msg.get("catnr"), freq_hz=msg.get("freq_hz"), decoder=msg.get("decoder"),
                                     mode=msg.get("mode"), pass_info=next((p for p in self.passes if p["key"] == msg.get("pass_key")), None))
        elif kind == "stop":
            await self._stop_session(reason="stopped by the user")
        elif kind == "tle_refresh":
            res = await self._tle_refresh(self._tle_targets(), force=True)
            if res.get("error"):
                raise ValueError(res["error"])
        elif kind == "tle_text":
            await self.tle_text(str(msg.get("text", "")))
        elif kind == "sstv_mode":
            m = msg.get("mode")
            self._sstv_mode = None if m in (None, "", "auto") else str(m)
            if self._sstv_mode and self._sstv_mode not in SSTV_MODES:
                self._sstv_mode = None
                raise ValueError("unknown SSTV mode")
            s = self.session
            if s is not None and hasattr(s.decoder, "set_mode"):
                s.decoder.set_mode(self._sstv_mode)
        else:
            raise ValueError(f"unknown message type {kind!r}")
