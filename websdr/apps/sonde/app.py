"""Radiosonde app: weather balloons between 400.15 and 406 MHz, several at once, on a map.

On top of the protocol of ``DecoderApp`` (WebSocket ``/sonde/ws``):

Server -> client JSON
  ``state`` + {auto, manual_hz, sections, home {lat, lon, alt}|null, channels [{freq, type, serial, manual, snr_db, width}],
             carriers [{freq, width, snr_db}], floor_db, totals {frames, sondes}}
  ``sondes``  {sondes: [summary]}  every second while there are any (``tracker.Sonde.summary``)
  ``track``   {serial, points: [[t, lat, lon, alt, speed, course, climb, temp, humidity, pressure]]}  once per sonde after connecting
  ``frame``   one decoded frame: {id, rx (epoch s), type, subtype, serial, frame, t, lat, lon, alt, ..., freq, level_db, ecc, point|null}
  ``cleared``
Client -> server JSON
  ``section`` {name: lower|middle|upper}, ``manual`` {freq_hz | null}, ``auto`` {enabled}, ``home`` {lat, lon, alt} (null = none), ``clear``
HTTP: ``api/sondes``, ``api/track/<serial>.csv | .gpx | .kml``.  Nothing is sent to any service.
"""
from __future__ import annotations

import collections
import math
import threading
import time
from pathlib import Path

from aiohttp import web

from ..decoder import DecoderApp
from .receiver import BAND, Receiver
from .tracker import Tracker, tidy, to_csv, to_gpx, to_kml

# Centres end in x5 kHz: sondes sit on multiples of 10 kHz, so the DC spike of the receiver falls between two of them.
SECTIONS = {"lower": 401.225e6, "middle": 403.025e6, "upper": 404.925e6}
MAX_LOG = 200
EXPORTS = {"csv": (to_csv, "text/csv"), "gpx": (to_gpx, "application/gpx+xml"), "kml": (to_kml, "application/vnd.google-earth.kml+xml")}


class SondeApp(DecoderApp):
    id = "sonde"
    title = "Radiosondes"
    icon = "🎈"
    description = "Weather balloons (RS41, DFM, M10, M20, iMet-4) at 400-406 MHz: position, profile and landing estimate"
    static_dir = Path(__file__).parent / "static"
    default_center_hz = SECTIONS["middle"]
    sample_rate = 2_400_000
    lower_rates = (1_024_000, 1_920_000)     # they see less of each section
    need_hz = 2_100_000

    def __init__(self, manager, **opts) -> None:
        super().__init__(manager, **opts)
        self.need_hz = min(self.need_hz, 0.875 * self.sample_rate)
        self.rx: Receiver | None = None
        self.auto = True
        self.manual: float | None = None
        self.tracker = Tracker()
        self.lock = threading.Lock()                           # tracker and log: short sections only
        self.log: collections.deque = collections.deque(maxlen=MAX_LOG)
        self._calib: dict = {}
        self._count = 0
        self._sent = 0.0

    # ------------------------------------------------------------ capture thread
    def configure(self, center_hz: float, fs: float) -> None:
        self.rx = Receiver(center_hz, fs, self._calib, self.auto, self.manual)

    def process(self, iq) -> list[dict]:
        found = self.rx.process(iq)
        now = time.time()
        out = []
        with self.lock:
            for m in found:
                r = self.tracker.update(m, now)
                if r is None:
                    continue
                self._count += 1
                msg = {"type": "frame", "id": self._count, "rx": round(now, 2), "kind": m["type"],
                       **tidy({k: v for k, v in m.items() if k != "type"})}
                self.log.append(msg)
                p = r[1]
                out.append({**msg, "point": p and [None if v is None else round(v, 5) for v in p]})
            if self.tracker.sondes and time.monotonic() - self._sent >= 1.0:
                self._sent = time.monotonic()
                out.append({"type": "sondes", "sondes": self.tracker.listing(now)})
        return out

    # ------------------------------------------------------------ protocol
    def extra_state(self) -> dict:
        rx, h = self.rx, self.tracker.home
        live = rx is not None and self._running
        return {"auto": self.auto, "manual_hz": self.manual, "sections": SECTIONS, "band": BAND,
                "home": None if h is None else {"lat": h[0], "lon": h[1], "alt": h[2]},
                "channels": [c.info() for c in list(rx.channels)] if live else [],
                "carriers": [{"freq": round(c["freq"]), "width": round(c["width"]), "snr_db": round(float(c["snr_db"]), 1)} for c in rx.carriers]
                if live else [],
                "floor_db": round(rx.finder.floor_db, 1) if live else None,
                "totals": {"frames": self._count, "sondes": len(self.tracker.sondes)}}

    def backlog(self) -> list[dict]:
        with self.lock:
            out = [{"type": "track", "serial": s.serial, "points": s.points()} for s in self.tracker.sondes.values()]
            return out + [{**m, "old": True} for m in self.log] + [{"type": "sondes", "sondes": self.tracker.listing(time.time())}]

    async def command(self, client, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "section":
            if msg.get("name") not in SECTIONS:
                raise ValueError(f"section must be one of {', '.join(SECTIONS)}")
            self.manual = None
            await self.set_hardware(center_hz=SECTIONS[msg["name"]])
        elif kind == "manual":
            await self._set_manual(msg.get("freq_hz"))
        elif kind == "auto":
            self.auto = bool(msg.get("enabled"))
            with self.dsp_lock:
                if self.rx:
                    self.rx.set_auto(self.auto)
        elif kind == "home":
            home = None
            if msg.get("lat") is not None and msg.get("lon") is not None:
                home = float(msg["lat"]), float(msg["lon"]), float(msg.get("alt") or 0)
                if not (all(map(math.isfinite, home)) and abs(home[0]) <= 90 and abs(home[1]) <= 180 and -500 <= home[2] <= 9000):
                    raise ValueError("position out of range")
            with self.lock:
                self.tracker.home = home
        elif kind == "clear":
            with self.lock:
                self.tracker.sondes.clear()
                self.log.clear()
                self._count = 0
            self.push({"type": "cleared"})
        else:
            await super().command(client, msg)
            return
        self.broadcast_state()

    async def _set_manual(self, freq) -> None:
        if freq is not None:
            freq = float(freq)
            if not 1e6 <= freq <= 6e9:
                raise ValueError("frequency out of range")
        self.manual = freq
        if freq is not None and not (self.rx and self.rx.inside(freq) and self._running):
            near = min(SECTIONS.values(), key=lambda c: abs(c - freq))
            await self.set_hardware(center_hz=near if abs(near - freq) < min(1.1e6, 0.45 * self.sample_rate) else freq + 105e3)      # not on the DC spike
        else:
            with self.dsp_lock:
                if self.rx:
                    self.rx.set_manual(freq)

    # ------------------------------------------------------------ http
    def routes(self, app: web.Application) -> None:
        async def sondes(_request):
            with self.lock:
                return web.json_response({"home": self.tracker.home, "sondes": self.tracker.listing(time.time())})

        async def track(request):
            fn, mime = EXPORTS[request.match_info["ext"]]
            with self.lock:
                s = self.tracker.sondes.get(request.match_info["serial"])
                if s is None:
                    raise web.HTTPNotFound(text="unknown sonde")
                text = fn(s)
            name = f"sonde_{s.serial}.{request.match_info['ext']}"
            return web.Response(text=text, content_type=mime, charset="utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"'})
        app.router.add_get("/api/sondes", sondes)
        app.router.add_get(r"/api/track/{serial:[A-Za-z0-9.\-]+}.{ext:csv|gpx|kml}", track)

    def status(self) -> dict:
        return {**super().status(), "sondes": len(self.tracker.sondes), "frames": self._count}

    def demo_install(self, device) -> None:
        from .synth import SondeDemo
        device.extra_signals.append(SondeDemo().render)
