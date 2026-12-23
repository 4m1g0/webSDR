"""State per sonde: position, track, launch / burst detection, observed wind and an estimate of the landing point.

Everything is computed on the sonde's own clock (frames may arrive with gaps; the demo flies in time-lapse), only the ageing uses
wall time.  Memory is bounded: number of sondes, points per track, age.
"""
from __future__ import annotations

import csv
import io
import math
from collections import OrderedDict
from datetime import datetime, timezone
from xml.sax.saxutils import escape, quoteattr

from .geo import look
from .rs41 import standard_pressure

MAX_SONDES = 50
MAX_POINTS = 4000                        # then every second one of the older half is dropped
FORGET_SECONDS = 6 * 3600.0
NEW_FLIGHT = 2 * 3600.0                  # jump of the sonde's clock that means another flight
LAYER = 250.0                            # m, wind profile
CHUTE = 5.0                              # m/s near the ground under the parachute, until the real descent is measured
FIELDS = ("time", "lat", "lon", "alt", "speed", "course", "climb", "temp", "humidity", "pressure")        # of a track point
_KEEP = ("type", "subtype", "frame", "battery", "sats", "burst_timer", "tx_freq", "firmware", "xdata", "encrypted", "clock", "ecc", "freq",
         "level_db", "snr_db")
_ROUND = {"lat": 5, "lon": 5, "alt": 1, "speed": 2, "course": 1, "climb": 2, "temp": 1, "humidity": 1, "pressure": 2, "battery": 2,
          "level_db": 1, "snr_db": 1, "freq": 0, "time": 1, "t": 1}


def tidy(d: dict) -> dict:
    return {k: round(v, _ROUND[k]) if k in _ROUND and v is not None else v for k, v in d.items()}


def density_ratio(h: float) -> float:
    """Air density over that at sea level (standard atmosphere)."""
    t = 288.15 - 0.0065 * h if h < 11000 else 216.65 if h < 20000 else 216.65 + 0.001 * (h - 20000) if h < 32000 else 228.65 + 0.0028 * (h - 32000)
    return standard_pressure(h) / 1013.25 * 288.15 / t


def offset(lat: float, lon: float, north: float, east: float) -> tuple[float, float]:
    """Move by metres."""
    la = lat + north / 111195.0
    return la, (lon + east / (111195.0 * max(0.01, math.cos(math.radians(lat)))) + 540) % 360 - 180


def ground_km(a, b) -> float:
    return look((a[0], a[1], 0.0), b[0], b[1], 0.0)[0]


class Sonde:
    def __init__(self, serial: str, wall: float) -> None:
        self.serial, self.first, self.last, self.frames = serial, wall, wall, 0
        self.info: dict = {}
        self._new_flight()

    def _new_flight(self) -> None:
        self.track: list[list] = []
        self.phase = "unknown"
        self.top: list | None = None
        self.launch: dict | None = None
        self.burst: dict | None = None
        self.landing: dict | None = None
        self.rate: float | None = None                         # climb rate over the last seconds
        self.wind: dict[int, list] = {}
        self.sink: list[float] = []                            # descent rates reduced to sea level
        self._recent: list[tuple[float, float]] = []
        self._still = 0
        self._ground = False
        self._odd = 0

    def update(self, m: dict, wall: float) -> list | None:
        """Take a decoded frame; returns the new track point, if any."""
        self.frames += 1
        self.last = wall
        self.info.update({k: m[k] for k in _KEEP if k in m})
        for k in ("temp", "humidity", "pressure"):
            if k in m:
                self.info[k] = m[k]
        if "lat" not in m:
            return None
        t = m.get("t", wall)
        p = [t] + [m.get(k) for k in FIELDS[1:]]
        if self.track:
            q = self.track[-1]
            dt = t - q[0]
            if abs(dt) > NEW_FLIGHT:
                self._new_flight()
            elif -60 < dt <= 0:
                return None                                    # the same second again, or the clock was corrected
            elif dt < 0 or ground_km(q[1:3], p[1:3]) * 1000 + abs(p[3] - q[3]) > 3000 + 700 * dt:
                self._odd += 1
                if self._odd < 5:                              # impossible jump: a damaged frame, unless it insists
                    return None
                self._new_flight()
            self._odd = 0
        self.info["t"] = t
        self.track.append(p)
        if len(self.track) > MAX_POINTS:
            h = MAX_POINTS // 2
            self.track = self.track[:h:2] + self.track[h:]
        self._flight(p)
        return p

    # -------------------------------------------------------- flight phases
    def _flight(self, p: list) -> None:
        t, alt = p[0], p[3]
        self._recent = [r for r in self._recent if 0 < t - r[0] <= 90][-60:]
        old = next((r for r in reversed(self._recent) if t - r[0] >= 8), None)
        self._recent.append((t, alt))
        self.rate = r = (alt - old[1]) / (t - old[0]) if old else p[6]
        if r is None:
            return
        if self.top is None or alt > self.top[3]:
            self.top = p
        speed = p[4] or 0.0
        if self.phase in ("unknown", "ground") and abs(r) < 0.7 and speed < 2:
            self._still += 1
            if self._still >= 5 and alt < 6000:
                self.phase, self._ground = "ground", True
                self.top = p
                self.launch = {"t": t, "lat": p[1], "lon": p[2], "alt": alt}
        elif self.phase in ("unknown", "ground", "ascent") and r > 1.0:
            self.phase = "ascent"
            self._still = 0
        elif self.phase in ("ascent", "unknown", "ground") and r < -2 and old and alt < self.top[3] - 100:
            if self.phase == "ascent":
                self.burst = {"t": self.top[0], "lat": self.top[1], "lon": self.top[2], "alt": self.top[3]}
            self.phase = "descent"
            self._still = 0
        elif self.phase == "descent" and abs(r) < 0.7 and speed < 1.5:
            self._still += 1
            if self._still >= 5:
                self.phase = "landed"
        else:
            self._still = 0
        if p[4] is not None and p[5] is not None and self.phase == "ascent":
            w = self.wind.setdefault(int(alt // LAYER), [0.0, 0.0, 0])
            c = math.radians(p[5])
            w[0] += p[4] * math.cos(c)
            w[1] += p[4] * math.sin(c)
            w[2] += 1
        if self.phase == "descent" and r < -1:
            self.sink = (self.sink + [-r * math.sqrt(density_ratio(alt))])[-40:]
        self.landing = self.predict()

    def predict(self) -> dict | None:
        """Descent under the parachute through the wind seen on the way up.  None without enough data."""
        if self.phase not in ("ascent", "descent") or len(self.wind) < 8:
            return None
        t, lat, lon, alt = self.track[-1][:4]
        ground = self.launch["alt"] if self.launch else 0.0
        lo, hi = int(ground // LAYER), int(alt // LAYER)
        if hi <= lo:
            return None
        known = {k: (w[0] / w[2], w[1] / w[2]) for k, w in self.wind.items()}
        need = [k for k in range(lo, hi + 1)]
        have = [k for k in need if k in known]
        if not have or have[0] * LAYER - ground > 1500 or len(have) < 0.6 * len(need) and (alt - ground) / len(have) > 3 * LAYER:
            return None
        s = sorted(self.sink)
        v0 = s[len(s) // 2] if len(s) >= 5 else CHUTE
        keys, h, dt = sorted(known), alt, 0.0
        while h > ground + 1:
            k = int((h - 0.5) // LAYER)
            step = min(h - ground, h - k * LAYER) if h > k * LAYER else LAYER
            v = v0 / math.sqrt(density_ratio(h - step / 2))
            a = max((i for i in keys if i <= k), default=keys[0])
            b = min((i for i in keys if i >= k), default=keys[-1])
            f = (k - a) / (b - a) if b > a else 0.0
            n, e = (known[a][i] * (1 - f) + known[b][i] * f for i in (0, 1))
            lat, lon = offset(lat, lon, n * step / v, e * step / v)
            dt += step / v
            h -= step
        return {"lat": round(lat, 5), "lon": round(lon, 5), "t": round(t + dt), "in_s": round(dt), "ground_alt": round(ground),
                "sink": round(v0, 1), "measured": len(s) >= 5, "if_now": self.phase == "ascent"}

    def summary(self, wall: float, home) -> dict:
        d = {"serial": self.serial, "first": round(self.first, 1), "last": round(self.last, 1), "age": round(wall - self.last, 1),
             "frames": self.frames, "phase": self.phase, "points": len(self.track), "rate": None if self.rate is None else round(self.rate, 1),
             "max_alt": round(self.top[3]) if self.top else None, **tidy(self.info),
             "launch": self.launch and tidy(self.launch) if self._ground and self.phase != "ground" else None,
             "burst": self.burst and tidy(self.burst), "landing": self.landing}
        if self.track:
            d.update(tidy(dict(zip(FIELDS[1:7], self.track[-1][1:7]))))
            if home:
                km, brg, el, slant = look(home, *self.track[-1][1:4])
                d.update(distance_km=round(km, 1), bearing=round(brg), elevation=round(el, 1), slant_km=round(slant, 1))
        return d

    def points(self) -> list:
        return [list(tidy(dict(zip(FIELDS, p))).values()) for p in self.track]


class Tracker:
    def __init__(self) -> None:
        self.sondes: OrderedDict[str, Sonde] = OrderedDict()
        self.home: tuple[float, float, float] | None = None
        self._once: OrderedDict[str, float] = OrderedDict()    # serials seen a single time

    def update(self, m: dict, wall: float) -> tuple[Sonde, list | None] | None:
        """None while the serial is not trustworthy: formats with weak checks must repeat it, a damaged RS41 frame opens nothing."""
        s = self.sondes.get(m["serial"])
        if s is None:
            if m["type"] == "RS41":
                if m["ecc"] < 0:
                    return None
            elif wall - self._once.pop(m["serial"], -1e9) > 60:
                self._once[m["serial"]] = wall
                while len(self._once) > 100:
                    self._once.popitem(last=False)
                return None
            s = self.sondes[m["serial"]] = Sonde(m["serial"], wall)
            while len(self.sondes) > MAX_SONDES:
                del self.sondes[min(self.sondes, key=lambda k: self.sondes[k].last)]
        return s, s.update(m, wall)

    def prune(self, wall: float) -> None:
        for k in [k for k, s in self.sondes.items() if wall - s.last > FORGET_SECONDS]:
            del self.sondes[k]

    def listing(self, wall: float) -> list[dict]:
        self.prune(wall)
        return [s.summary(wall, self.home) for s in self.sondes.values()]


# ---------------------------------------------------------------- exports

def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_csv(s: Sonde) -> str:
    f = io.StringIO()
    w = csv.writer(f)
    w.writerow(("time_utc", "lat", "lon", "alt_m", "speed_ms", "course_deg", "climb_ms", "temp_c", "humidity_pct", "pressure_hpa"))
    for p in s.points():
        w.writerow([iso(p[0])] + ["" if v is None else v for v in p[1:]])
    return f.getvalue()


def to_gpx(s: Sonde) -> str:
    name = escape(f"{s.info.get('subtype', '')} {s.serial}".strip())
    wp = "".join(f'<wpt lat="{q["lat"]:.5f}" lon="{q["lon"]:.5f}"><ele>{q.get("alt", 0):.0f}</ele><name>{n}</name></wpt>\n'
                 for n, q in (("Burst", s.burst), ("Predicted landing (estimate)", s.landing)) if q)
    pts = "".join(f'<trkpt lat="{p[1]:.5f}" lon="{p[2]:.5f}"><ele>{p[3]:.1f}</ele><time>{iso(p[0])}</time></trkpt>\n' for p in s.track)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="WebSDR" xmlns="http://www.topografix.com/GPX/1/1">\n'
            f"{wp}<trk><name>{name}</name><trkseg>\n{pts}</trkseg></trk>\n</gpx>\n")


def to_kml(s: Sonde) -> str:
    name = escape(f"{s.info.get('subtype', '')} {s.serial}".strip())
    marks = [("Last position", s.track[-1][1:4])] if s.track else []
    if s.burst:
        marks.append(("Burst", (s.burst["lat"], s.burst["lon"], s.burst["alt"])))
    if s.landing:
        marks.append(("Predicted landing (estimate)", (s.landing["lat"], s.landing["lon"], 0.0)))
    pm = "".join(f"<Placemark><name>{n}</name><Point><altitudeMode>absolute</altitudeMode><coordinates>{q[1]:.5f},{q[0]:.5f},{q[2]:.0f}"
                 "</coordinates></Point></Placemark>\n" for n, q in marks)
    line = " ".join(f"{p[2]:.5f},{p[1]:.5f},{p[3]:.0f}" for p in s.track)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            f"<name>{name}</name>\n<Style id={quoteattr('t')}><LineStyle><color>ffffc24c</color><width>3</width></LineStyle></Style>\n{pm}"
            f"<Placemark><name>Track</name><styleUrl>#t</styleUrl><LineString><altitudeMode>absolute</altitudeMode><coordinates>{line}"
            "</coordinates></LineString></Placemark>\n</Document></kml>\n")
