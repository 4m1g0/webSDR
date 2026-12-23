"""AIS app: ships, base stations, buoys and emergency beacons on 161.975 / 162.025 MHz.  See docs/ais.md.

Protocol: that of ``DecoderApp`` plus
  ``state``    also {home:[lat,lon]|null, out_of_span, now, alerts:[...], stats{messages, per_min{A,B}, vessels, with_position,
               bad_crc, max_range_km, freq_offset_hz, cpu_load}}
  ``vessels``  {now, full, vessels:[...], removed:[mmsi]}: everything with trails after connecting (full), later once per
               second what changed, without trails
  ``message``  {id, t, ch, msg (type), mmsi, name, info, nmea:[...], level_db, snr_db, freq_hz}, one per decoded message
  ``alert``    {mmsi, kind, title, active (null: unknown), ...}: an emergency beacon appeared or changed; ``cleared``
Client -> server: ``home`` {lat, lon} (null = none), ``clear``.
HTTP: ``api/vessels``, ``api/vessels.csv``, ``api/nmea`` (last messages as text), ``api/status``.
"""
from __future__ import annotations

import collections
import csv
import io
import statistics
import threading
import time
from pathlib import Path

from aiohttp import web

from ..decoder import DecoderApp
from .modem import AisReceiver
from .parser import nmea, parse
from .tracker import Tracker

LOG_SIZE = 1000                         # messages kept for api/nmea
LOG_SENT = 100                          # and sent to a new client
FLUSH_S = 1.0
_CSV = ("mmsi", "kind", "class", "name", "callsign", "imo", "country", "ship_type", "ship_type_text", "status_text", "lat", "lon", "speed",
        "course", "heading", "destination", "eta", "draught", "length", "beam", "altitude", "aid_type_text", "distance_km", "bearing",
        "messages", "first", "seen", "level_db")


def _cell(v):
    """Text from the air must not become a formula in a spreadsheet."""
    return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v


def _info(m: dict) -> str:
    """One line about a message for the log."""
    out = []
    if m.get("lat") is not None:
        out.append(f"{m['lat']:.4f}, {m['lon']:.4f}")
    if m.get("speed") is not None:
        out.append(f"{m['speed']:g} kn")
    for k in ("utc", "text", "name", "callsign", "destination"):
        if m.get(k):
            out.append(str(m[k]))
    return " · ".join(out)


class AisApp(DecoderApp):
    id = "ais"
    title = "AIS"
    icon = "🚢"
    description = "Ships, buoys and emergency beacons (AIS, 162 MHz) with map, table and NMEA output"
    static_dir = Path(__file__).parent / "static"
    default_center_hz = 162.0e6
    sample_rate = 1_024_000
    need_hz = 100e3

    def __init__(self, manager, **opts) -> None:
        super().__init__(manager, **opts)
        self.tracker = Tracker()
        self.log: collections.deque = collections.deque(maxlen=LOG_SIZE)
        self._lock = threading.Lock()                                  # tracker, log and counters
        self._rx: AisReceiver | None = None
        self._times: collections.deque = collections.deque(maxlen=10000)     # (time, channel) of the last minute
        self._offsets: collections.deque = collections.deque(maxlen=101)
        self._count = self._seq = self._bad = 0
        self._cpu = 0.0
        self._flushed = 0.0

    # ------------------------------------------------------------ decoding (capture thread)
    def configure(self, center_hz: float, fs: float) -> None:
        if self._rx is not None:
            self._bad += self._rx.bad_crc
        self._rx = AisReceiver(center_hz, fs)
        self._offsets.clear()

    def process(self, iq) -> list[dict]:
        t0 = time.thread_time()
        found = self._rx.process(iq)
        now = time.time()
        with self._lock:
            out = [x for f in found for x in self._message(f, now)]
            while self._times and now - self._times[0][0] > 60.0:
                self._times.popleft()
            if not 0 <= now - self._flushed < FLUSH_S:
                self._flushed = now
                self.tracker.expire(now)
                changed, removed = self.tracker.take_changes()
                if changed or removed:
                    out.append({"type": "vessels", "now": now, "full": False, "vessels": changed, "removed": removed})
        load = (time.thread_time() - t0) * self.sample_rate / max(1, len(iq))
        self._cpu += 0.05 * (load - self._cpu)
        return out

    def _message(self, f: dict, now: float) -> list[dict]:
        m = parse(f["bits"])
        if m is None:
            return []
        self._count += 1
        radio = {k: f[k] for k in ("ch", "level_db", "snr_db", "freq_hz")}
        lines = nmea(f["bits"], f["ch"], self._seq)
        self._seq += len(lines) > 1
        self._times.append((now, f["ch"]))
        self._offsets.append(f["freq_hz"])
        alert = self.tracker.update(m, now, **radio)
        entry = {"type": "message", "id": self._count, "t": round(now, 2), "msg": m["type"], "mmsi": m["mmsi"],
                 "name": self.tracker.vessels[m["mmsi"]].get("name"), "info": _info(m), "nmea": lines, **radio}
        self.log.append(entry)
        return [entry] + ([{"type": "alert", **alert}] if alert else [])

    # ------------------------------------------------------------ state and commands
    def extra_state(self) -> dict:
        with self._lock:
            t, v = self.tracker, self.tracker.vessels
            per = collections.Counter(ch for _, ch in self._times)
            return {"home": list(t.home) if t.home else None, "out_of_span": bool(self._rx and self._rx.out_of_span), "now": time.time(),
                    "alerts": [dict(a) for a in t.alerts.values()],
                    "stats": {"messages": self._count, "per_min": {"A": per["A"], "B": per["B"]}, "vessels": len(v),
                              "with_position": sum(x["lat"] is not None for x in v.values()),
                              "bad_crc": self._bad + (self._rx.bad_crc if self._rx else 0), "max_range_km": round(t.max_range_km, 1),
                              "freq_offset_hz": round(statistics.median(self._offsets)) if self._offsets else None,
                              "cpu_load": round(self._cpu, 3)}}

    def backlog(self) -> list[dict]:
        with self._lock:
            return [{"type": "vessels", "now": time.time(), "full": True, "vessels": self.tracker.listing(), "removed": []},
                    *list(self.log)[-LOG_SENT:]]

    async def command(self, client, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "home":
            lat, lon = msg.get("lat"), msg.get("lon")
            home = None
            if lat is not None and lon is not None:
                home = (float(lat), float(lon))
                if not (-90 <= home[0] <= 90 and -180 <= home[1] <= 180):
                    raise ValueError("home out of range")
            with self._lock:
                self.tracker.set_home(home)
        elif kind == "clear":
            with self._lock:
                self.tracker.clear()
                self.log.clear()
                self._times.clear()
                self._offsets.clear()
                self._count = self._bad = 0
                if self._rx:
                    self._bad = -self._rx.bad_crc
            self.push({"type": "cleared"})
        else:
            raise ValueError(f"unknown message type {kind!r}")
        self.broadcast_state()

    def status(self) -> dict:
        return {**super().status(), "vessels": len(self.tracker.vessels), "messages": self._count}

    # ------------------------------------------------------------ http
    def routes(self, app: web.Application) -> None:
        app.router.add_get("/api/vessels", self._api_vessels)
        app.router.add_get("/api/vessels.csv", self._api_csv)
        app.router.add_get("/api/nmea", self._api_nmea)

    async def _api_vessels(self, _request):
        with self._lock:
            return web.json_response({"now": time.time(), "home": self.tracker.home, "vessels": self.tracker.listing()})

    async def _api_csv(self, _request):
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(_CSV)
        with self._lock:
            for v in self.tracker.vessels.values():
                w.writerow([_cell(v.get(k)) for k in _CSV])
        return web.Response(text=out.getvalue(), content_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="ais-vessels.csv"'})

    async def _api_nmea(self, _request):
        with self._lock:
            text = "".join(line + "\r\n" for m in self.log for line in m["nmea"])
        return web.Response(text=text, content_type="text/plain")

    def demo_install(self, device) -> None:
        from .synth import AisDemo
        device.extra_signals.append(AisDemo().render)
