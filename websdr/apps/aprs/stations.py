"""Per-station state built from decoded APRS packets (event-loop thread only, no locking)."""
from __future__ import annotations

import re
from collections import OrderedDict

from .parser import distance_bearing

TRACK_MAX = 200
_GENERIC_PATH = re.compile(r"^(WIDE\d?|RELAY|TRACE\d?|TCPIP|TCPXX|RFONLY|NOGATE|ECHO|GATE|NORD|SUD|CANADA|qA.)(-\d)?$", re.I)


class StationDB:
    def __init__(self, max_stations: int = 2000) -> None:
        self.max_stations = max_stations
        self.stations: OrderedDict[str, dict] = OrderedDict()
        self.home: tuple[float, float] | None = None
        self.changed = False

    def clear(self) -> None:
        self.stations.clear()
        self.changed = True

    def set_home(self, home: tuple[float, float] | None) -> None:
        self.home = home
        for st in self.stations.values():
            self._distance(st)
        self.changed = True

    def _distance(self, st: dict) -> None:
        if self.home and st.get("lat") is not None:
            d, b = distance_bearing(self.home[0], self.home[1], st["lat"], st["lon"])
            st["distance_km"], st["bearing"] = round(d, 1), round(b)
        else:
            st.pop("distance_km", None)
            st.pop("bearing", None)

    def _get(self, call: str, t: float) -> dict:
        st = self.stations.get(call)
        if st is None:
            st = {"call": call, "first_heard": t, "last_heard": t, "packets": 0, "track": [], "digi": False, "igate": False,
                  "weather": None, "object": False}
            self.stations[call] = st
            while len(self.stations) > self.max_stations:
                self.stations.popitem(last=False)
        self.stations.move_to_end(call)
        return st

    def update(self, pkt: dict, t: float) -> None:
        """``pkt``: ``{"src","dst","path":[{"call","h"}],"aprs":{parsed}}``."""
        self.changed = True
        a = pkt["aprs"]
        st = self._get(pkt["src"], t)
        st["last_heard"] = t
        st["packets"] += 1
        st["dst"] = pkt["dst"]
        st["path"] = ",".join(p["call"] + ("*" if p["h"] else "") for p in pkt["path"])
        st["type"] = a.get("type")
        for p in pkt["path"]:                                           # a used digipeater is a digi
            if p["h"] and not _GENERIC_PATH.match(p["call"]):
                self._get(p["call"].split("*")[0], t)["digi"] = True
                self.stations[p["call"]]["last_heard_via"] = t
        if any(re.match(r"^qA[A-Za-z]$", p["call"]) for p in pkt["path"]):
            st["igate"] = True
        target = st
        if a.get("type") in ("object", "item") and a.get("object"):
            o = a["object"]
            target = self._get(o["name"], t)
            target["object"] = True
            target["owner"] = pkt["src"]
            target["killed"] = not o["live"]
            target["last_heard"] = t
            target["packets"] += 1
            target["type"] = a["type"]
        if a.get("lat") is not None and a.get("lon") is not None:
            self._set_position(target, a, t)
        if a.get("symbol"):
            code = a.get("symbol_code")
            if target is st and code in ("#", "&") and (a.get("symbol_table") or "/") in "/\\":
                if code == "#":
                    st["digi"] = True
                else:
                    st["igate"] = True
            target["symbol"] = a["symbol"]
            target["symbol_name"] = a.get("symbol_name")
            if a.get("overlay"):
                target["overlay"] = a["overlay"]
        for k in ("course", "speed_kmh", "altitude_m", "phg", "range_km", "mice_message", "timestamp"):
            if k in a:
                target[k] = a[k]
        if a.get("comment"):
            target["comment"] = a["comment"]
        if a.get("type") == "status":
            st["status"] = a.get("comment")
        if a.get("weather"):
            target["weather"] = dict(a["weather"], t=t)
        if a.get("telemetry"):
            st["telemetry"] = a["telemetry"]
        if a.get("type") == "message":
            st["messages"] = st.get("messages", 0) + 1

    def _set_position(self, st: dict, a: dict, t: float) -> None:
        st["lat"], st["lon"] = a["lat"], a["lon"]
        tr = st["track"]
        pt = [round(t, 1), round(a["lat"], 5), round(a["lon"], 5)]
        if not tr or (tr[-1][1], tr[-1][2]) != (pt[1], pt[2]):
            tr.append(pt)
            if len(tr) > TRACK_MAX:
                del tr[0]
        st["pos_time"] = t
        self._distance(st)

    def listing(self, track_points: int = 40) -> list[dict]:
        out = []
        for st in self.stations.values():
            d = dict(st)
            d["track"] = st["track"][-track_points:]
            out.append(d)
        return out
