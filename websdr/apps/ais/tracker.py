"""Vessel table fed with parsed AIS messages: latest value of every field, trail, range from the receiver, ageing and alerts."""
from __future__ import annotations

import math

MAX_VESSELS = 3000
MAX_TRAIL = 200
TRAIL_MIN_KM = 0.03
AGE_S = {"base": 3600.0, "aton": 3600.0, "sart": 3600.0, "mob": 3600.0, "epirb": 3600.0}      # others: DEFAULT_AGE_S
DEFAULT_AGE_S = 1800.0
FINE_S = 180.0                           # a coarse position (message 27) does not replace a fine one younger than this
ALERT_KINDS = {"sart": "AIS-SART", "mob": "Man overboard (MOB)", "epirb": "EPIRB-AIS"}
ALERT_S = 600.0                          # an alert stays this long after the last message of the device

_COPY = ("country", "class", "name", "callsign", "imo", "ship_type", "ship_type_text", "dim", "length", "beam", "destination", "eta",
         "draught", "epfd", "status", "status_text", "turn", "speed", "course", "heading", "altitude", "utc", "aid_type_text",
         "off_position", "virtual", "text", "mothership")
_DYNAMIC = {"speed", "course", "heading", "turn", "status", "status_text", "altitude", "off_position", "utc", "destination", "eta"}
#          ^ a message that carries one of these as "not available" clears it; the rest only change to a real value


def range_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    """Great-circle distance (km) and initial bearing (degrees)."""
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    b = math.atan2(math.sin(dl) * math.cos(p2), math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(a))), math.degrees(b) % 360


class Tracker:
    def __init__(self) -> None:
        self.vessels: dict[int, dict] = {}
        self.alerts: dict[int, dict] = {}
        self.home: tuple[float, float] | None = None
        self.max_range_km = 0.0
        self._changed: set[int] = set()
        self._removed: set[int] = set()

    def update(self, m: dict, now: float, **radio) -> dict | None:
        """Add a parsed message (``radio``: ch, level_db, snr_db, freq_hz).  -> an alert when one starts or changes."""
        mmsi = m["mmsi"]
        v = self.vessels.get(mmsi)
        if v is None:
            if len(self.vessels) >= MAX_VESSELS:
                self._drop(min(self.vessels, key=lambda k: self.vessels[k]["seen"]))
            v = self.vessels[mmsi] = {"mmsi": mmsi, "kind": m["kind"], "class": "A" if m["kind"] == "ship" else None, "first": now,
                                      "messages": 0, "lat": None, "lon": None, "pos_time": None, "trail": []}
            self._removed.discard(mmsi)
        coarse = bool(m.get("coarse"))
        old_fix = v["pos_time"] is None or now - v["pos_time"] > FINE_S or v.get("coarse", False)
        if not coarse or old_fix:
            for k in _COPY:
                if k in m and (m[k] is not None or k in _DYNAMIC):
                    v[k] = m[k]
            if m.get("lat") is not None:
                self._position(v, m["lat"], m["lon"], now, coarse)
        if m["type"] == 24 and v["kind"] == "ship":
            v["class"] = "B"
        v.update(radio, messages=v["messages"] + 1, seen=now)
        self._changed.add(mmsi)
        return self._alert(v, m, now) if m["kind"] in ALERT_KINDS else None

    def _position(self, v, lat, lon, now, coarse):
        v.update(lat=lat, lon=lon, pos_time=now, coarse=coarse)
        self._range(v)
        if v.get("distance_km") is not None and not coarse:
            self.max_range_km = max(self.max_range_km, v["distance_km"])
        t = v["trail"]
        if not coarse and v["kind"] not in ("base", "aton") and \
                (not t or range_bearing(t[-1][1], t[-1][2], lat, lon)[0] >= TRAIL_MIN_KM):
            t.append([round(now, 1), lat, lon])
            if len(t) > MAX_TRAIL:
                del t[0]

    def _range(self, v):
        if self.home is None or v["lat"] is None:
            v["distance_km"] = v["bearing"] = None
        else:
            d, b = range_bearing(*self.home, v["lat"], v["lon"])
            v["distance_km"], v["bearing"] = round(d, 2), round(b, 1)

    def _alert(self, v, m, now):
        """Emergency beacons.  They say themselves whether it is a test: status 14 / 15 or the text of message 14."""
        text = (m.get("text") or "").upper()
        active = {14: True, 15: False}.get(m.get("status")) if "status" in m else \
            True if "ACTIVE" in text else False if "TEST" in text else None
        a = self.alerts.get(v["mmsi"])
        new = a is None or active is not None and active != a["active"]
        if a is None:
            a = self.alerts[v["mmsi"]] = {"mmsi": v["mmsi"], "kind": v["kind"], "title": ALERT_KINDS[v["kind"]], "active": active,
                                          "first": now}
            if len(self.alerts) > 100:
                del self.alerts[min(self.alerts, key=lambda k: self.alerts[k]["seen"] if k != v["mmsi"] else now)]
        if active is not None:
            a["active"] = active
        a.update(seen=now, lat=v["lat"], lon=v["lon"], distance_km=v.get("distance_km"), bearing=v.get("bearing"), text=v.get("text"))
        return dict(a) if new else None

    def set_home(self, home: tuple[float, float] | None) -> None:
        self.home = home
        self.max_range_km = 0.0
        for v in self.vessels.values():
            self._range(v)
            if v.get("distance_km") is not None and not v.get("coarse"):
                self.max_range_km = max(self.max_range_km, v["distance_km"])
        self._changed.update(self.vessels)

    def clear(self) -> None:
        self.vessels.clear()
        self.alerts.clear()
        self._changed.clear()
        self._removed.clear()
        self.max_range_km = 0.0

    def _drop(self, mmsi):
        del self.vessels[mmsi]
        self._changed.discard(mmsi)
        self._removed.add(mmsi)

    def expire(self, now: float) -> None:
        for k in [k for k, v in self.vessels.items() if now - v["seen"] > AGE_S.get(v["kind"], DEFAULT_AGE_S)]:
            self._drop(k)
        for k in [k for k, a in self.alerts.items() if now - a["seen"] > ALERT_S]:
            del self.alerts[k]

    @staticmethod
    def public(v: dict, trail: bool) -> dict:
        return {k: list(x) if k == "trail" else x for k, x in v.items() if trail or k != "trail"}

    def listing(self) -> list[dict]:
        return [self.public(v, True) for v in self.vessels.values()]

    def take_changes(self) -> tuple[list[dict], list[int]]:
        """What changed since the last call: (vessels without their trails, MMSIs dropped)."""
        out = [self.public(self.vessels[k], False) for k in self._changed], sorted(self._removed)
        self._changed, self._removed = set(), set()
        return out
