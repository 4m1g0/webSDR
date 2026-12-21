"""Aircraft table: merges decoded Mode S frames into per-aircraft state (positions via CPR, trails, stats, range plot)."""
from __future__ import annotations

import collections
import math
import time

from .modes import EMERGENCY_SQUAWKS, cpr_global, cpr_local, cpr_surface_global

EARTH_KM = 6371.0088
EXPIRE_S = 90.0
CPR_PAIR_S = 10.0
MAX_JUMP_KM_PER_S = 0.6             # ~2100 km/h: anything faster between two fixes is a CPR/decoding error
BEARING_BINS = 72


def haversine_km(la1, lo1, la2, lo2) -> float:
    p1, p2 = math.radians(la1), math.radians(la2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lo2 - lo1) / 2) ** 2
    return 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(la1, lo1, la2, lo2) -> float:
    p1, p2, dl = math.radians(la1), math.radians(la2), math.radians(lo2 - lo1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


class Aircraft:
    def __init__(self, icao: str, t: float) -> None:
        self.icao = icao
        self.first = self.last = t
        self.callsign = self.squawk = self.category = None
        self.alt = self.gs = self.track = self.vrate = None
        self.lat = self.lon = None
        self.pos_t = 0.0
        self.even = self.odd = None            # (lat_cpr, lon_cpr, t)
        self.surface = False
        self.messages = 0
        self.rssi = None                       # smoothed power (linear amplitude^2) -> dBFS
        self.trail: collections.deque = collections.deque(maxlen=60)
        self.alt_hist: collections.deque = collections.deque(maxlen=90)
        self._last_trail = 0.0
        self._last_alt_hist = 0.0
        self.max_dist = 0.0
        self.dist = self.bearing = None
        self.emergency = None

    def to_json(self, now: float) -> dict:
        d = {"hex": self.icao.lower(), "flight": self.callsign, "squawk": self.squawk, "category": self.category,
             "alt_baro": self.alt, "gs": None if self.gs is None else round(self.gs, 1),
             "track": None if self.track is None else round(self.track, 1), "baro_rate": self.vrate,
             "lat": None if self.lat is None else round(self.lat, 5), "lon": None if self.lon is None else round(self.lon, 5),
             "seen": round(now - self.last, 1), "seen_pos": round(now - self.pos_t, 1) if self.lat is not None else None,
             "messages": self.messages, "rssi": None if self.rssi is None else round(self.rssi, 1),
             "distance_km": None if self.dist is None else round(self.dist, 1),
             "bearing": None if self.bearing is None else round(self.bearing, 1),
             "emergency": self.emergency, "surface": self.surface}
        return d


class Tracker:
    def __init__(self, home=None, trail_len: int = 60) -> None:
        self.home = tuple(home) if home else None
        self.trail_len = trail_len
        self.aircraft: dict[str, Aircraft] = {}
        self.messages = 0
        self.positions = collections.deque()       # timestamps of decoded positions (for positions/min)
        self.msg_times = collections.deque()
        self.range_bins = [0.0] * BEARING_BINS
        self.max_range = 0.0
        self.max_range_icao = None
        self.cpr_global_ok = self.cpr_local_ok = self.cpr_rejected = 0
        self.emergencies: list[dict] = []          # new emergency events to be drained by the app

    def set_home(self, home) -> None:
        self.home = tuple(home) if home else None
        self.range_bins = [0.0] * BEARING_BINS
        self.max_range = 0.0
        self.max_range_icao = None
        for a in self.aircraft.values():
            self._update_geo(a)

    def set_trail_len(self, n: int) -> None:
        self.trail_len = max(0, min(int(n), 500))
        for a in self.aircraft.values():
            a.trail = collections.deque(a.trail, maxlen=max(self.trail_len, 1))

    def reset(self) -> None:
        self.aircraft.clear()
        self.range_bins = [0.0] * BEARING_BINS
        self.max_range = 0.0

    # ------------------------------------------------------------------------------------------
    def ingest(self, f: dict, t: float | None = None) -> Aircraft | None:
        t = time.time() if t is None else t
        icao = f["icao"]
        a = self.aircraft.get(icao)
        if a is None:
            a = Aircraft(icao, t)
            a.trail = collections.deque(maxlen=max(self.trail_len, 1))
            self.aircraft[icao] = a
        a.last = t
        a.messages += 1
        self.messages += 1
        self.msg_times.append(t)
        rs = f.get("rssi_dbfs")
        if rs is not None:
            a.rssi = rs if a.rssi is None else 0.8 * a.rssi + 0.2 * rs
        kind = f.get("kind")
        if kind == "ident":
            a.callsign = f["callsign"] or a.callsign
            a.category = f["category"]
        elif kind == "vel":
            if f.get("gs") is not None:
                a.gs, a.track = f["gs"], f["track"]
            elif f.get("track") is not None:
                a.track = f["track"]
            if f.get("vrate") is not None:
                a.vrate = f["vrate"]
        elif kind == "squawk":
            self._set_squawk(a, f["squawk"], t)
        elif kind == "alt":
            self._set_alt(a, f.get("alt"), t)
        elif kind == "pos":
            self._set_alt(a, f.get("alt"), t)
            a.surface = False
            self._position(a, f, t, surface=False)
        elif kind == "surface":
            a.surface = True
            if f.get("gs") is not None:
                a.gs = f["gs"]
            if f.get("track") is not None:
                a.track = f["track"]
            a.alt = 0
            self._position(a, f, t, surface=True)
        elif kind == "status":
            if f.get("emergency"):
                a.emergency = ["", "general", "medical", "minimum fuel", "no comms", "unlawful interference", "downed"][min(f["emergency"], 6)]
        return a

    def _set_alt(self, a: Aircraft, alt, t: float) -> None:
        if alt is None:
            return
        a.alt = alt
        if t - a._last_alt_hist >= 2.0:
            a._last_alt_hist = t
            a.alt_hist.append((round(t, 1), alt))

    def _set_squawk(self, a: Aircraft, sq: str, t: float) -> None:
        a.squawk = sq
        if sq in EMERGENCY_SQUAWKS:
            if a.emergency != sq:
                a.emergency = sq
                self.emergencies.append({"hex": a.icao.lower(), "flight": a.callsign, "squawk": sq, "reason": EMERGENCY_SQUAWKS[sq], "t": t})
        elif a.emergency in EMERGENCY_SQUAWKS:
            a.emergency = None

    # ------------------------------------------------------------------------------------------
    def _position(self, a: Aircraft, f: dict, t: float, surface: bool) -> None:
        cpr = (f["lat_cpr"], f["lon_cpr"], t)
        if f["odd"]:
            a.odd = cpr
        else:
            a.even = cpr
        res = None
        ref = None
        if a.lat is not None and t - a.pos_t < 60:
            ref = (a.lat, a.lon)
        elif self.home is not None:
            ref = self.home
        pair = a.even is not None and a.odd is not None and abs(a.even[2] - a.odd[2]) <= CPR_PAIR_S
        if pair:
            odd_latest = a.odd[2] > a.even[2]
            if surface:
                if ref is not None:
                    res = cpr_surface_global(a.even[0], a.even[1], a.odd[0], a.odd[1], odd_latest, ref[0], ref[1])
            else:
                res = cpr_global(a.even[0], a.even[1], a.odd[0], a.odd[1], odd_latest)
            if res is not None:
                self.cpr_global_ok += 1
        if res is None and ref is not None and not surface:
            # single-message local decode: valid within ~180 NM of the reference
            r = cpr_local(f["lat_cpr"], f["lon_cpr"], f["odd"], ref[0], ref[1])
            if haversine_km(ref[0], ref[1], r[0], r[1]) < 300:
                res = r
                self.cpr_local_ok += 1
        if res is None:
            return
        lat, lon = res
        if not (-90 <= lat <= 90):
            return
        # sanity: receiver range and jump check
        if self.home is not None and haversine_km(self.home[0], self.home[1], lat, lon) > 800 and not surface:
            self.cpr_rejected += 1
            return
        if a.lat is not None:
            dt = max(t - a.pos_t, 0.2)
            dist = haversine_km(a.lat, a.lon, lat, lon)
            if dist > 15 + MAX_JUMP_KM_PER_S * dt:
                self.cpr_rejected += 1
                if dt > 30:
                    a.lat = a.lon = None        # stale: start again from the next pair
                return
        a.lat, a.lon, a.pos_t = lat, lon, t
        self.positions.append(t)
        if self.trail_len and t - a._last_trail >= 1.0:
            a._last_trail = t
            a.trail.append((round(lat, 5), round(lon, 5)))
        self._update_geo(a)

    def _update_geo(self, a: Aircraft) -> None:
        if self.home is None or a.lat is None:
            a.dist = a.bearing = None
            return
        a.dist = haversine_km(self.home[0], self.home[1], a.lat, a.lon)
        a.bearing = bearing_deg(self.home[0], self.home[1], a.lat, a.lon)
        b = int(a.bearing / (360.0 / BEARING_BINS)) % BEARING_BINS
        if a.dist > self.range_bins[b]:
            self.range_bins[b] = a.dist
        if a.dist > self.max_range:
            self.max_range, self.max_range_icao = a.dist, a.icao

    # ------------------------------------------------------------------------------------------
    def expire(self, now: float) -> None:
        for k in [k for k, a in self.aircraft.items() if now - a.last > EXPIRE_S]:
            del self.aircraft[k]
        while self.positions and now - self.positions[0] > 60:
            self.positions.popleft()
        while self.msg_times and now - self.msg_times[0] > 10:
            self.msg_times.popleft()

    def snapshot(self, now: float | None = None, with_trails: bool = True) -> list[dict]:
        now = time.time() if now is None else now
        self.expire(now)
        out = []
        for a in self.aircraft.values():
            d = a.to_json(now)
            if with_trails:
                d["trail"] = [list(p) for p in a.trail]
                d["alt_hist"] = [v for _, v in a.alt_hist]
            out.append(d)
        return out

    def stats(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        self.expire(now)
        mr = 0.0
        if self.msg_times:
            span = max(now - self.msg_times[0], 1.0)
            mr = len(self.msg_times) / min(span, 10.0)
        return {"aircraft": len(self.aircraft), "with_position": sum(1 for a in self.aircraft.values() if a.lat is not None),
                "msg_per_s": round(mr, 1), "positions_per_min": len(self.positions), "max_range_km": round(self.max_range, 1),
                "max_range_icao": self.max_range_icao, "messages": self.messages, "cpr_global": self.cpr_global_ok,
                "cpr_local": self.cpr_local_ok, "cpr_rejected": self.cpr_rejected}
