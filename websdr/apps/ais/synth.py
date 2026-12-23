"""AIS message encoders, GMSK burst synthesis and the demo traffic (fictional vessels in the Strait of Gibraltar).

``AisDemo.render(center_hz, fs, idx)`` is a pure function of the sample index: vessel positions depend on the time of the slot
(sample index / fs) and every burst is interpolated from its phase at 96 kS/s, so any chunking gives the same samples.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

from .modem import BAUD, CHANNELS, frame_bits, gmsk_phase, nrzi_levels
from .parser import SIXBIT

SLOT_S = 60.0 / 2250
_SPS = 10


# ------------------------------------------------------------------ encoders (message bits, whole bytes)

def pack(*fields) -> str:
    """(value, bits) pairs -> '0'/'1' text; a str value is six-bit text padded with '@'; padded to a whole byte."""
    out = ""
    for v, n in fields:
        if isinstance(v, str):
            out += "".join(f"{SIXBIT.index(c):06b}" for c in v.upper()[:n // 6].ljust(n // 6, "@")).ljust(n, "0")
        else:
            out += f"{int(v) & ((1 << n) - 1):0{n}b}"
    return out + "0" * (-len(out) % 8)


def _ll(lat, lon, scale=600000.0, nlon=28):
    return (round(181 * scale) if lon is None else round(lon * scale), nlon), \
           (round(91 * scale) if lat is None else round(lat * scale), nlon - 1)


def _tenths(v, na):
    return na if v is None else round(v * 10)


def msg_position(mmsi, lat, lon, speed=None, course=None, heading=None, status=15, turn=-128, second=60, msg=1) -> str:
    return pack((msg, 6), (0, 2), (mmsi, 30), (status, 4), (turn, 8), (_tenths(speed, 1023), 10), (0, 1), *_ll(lat, lon),
                (_tenths(course, 3600), 12), (511 if heading is None else heading, 9), (second, 6), (0, 2), (0, 3), (0, 1), (0, 19))


def msg_base(mmsi, lat, lon, y=0, mo=0, d=0, h=24, mi=60, s=60, msg=4) -> str:
    return pack((msg, 6), (0, 2), (mmsi, 30), (y, 14), (mo, 4), (d, 5), (h, 5), (mi, 6), (s, 6), (1, 1), *_ll(lat, lon), (7, 4),
                (0, 10), (0, 1), (0, 19))


def msg_static(mmsi, name, callsign="", imo=0, ship_type=0, dim=(0, 0, 0, 0), eta=(0, 0, 24, 60), draught=0.0, dest="") -> str:
    a, b, c, d = dim
    return pack((5, 6), (0, 2), (mmsi, 30), (0, 2), (imo, 30), (callsign, 42), (name, 120), (ship_type, 8), (a, 9), (b, 9), (c, 6), (d, 6),
                (1, 4), (eta[0], 4), (eta[1], 5), (eta[2], 5), (eta[3], 6), (round(draught * 10), 8), (dest, 120), (0, 1), (0, 1))


def msg_aircraft(mmsi, lat, lon, altitude, speed, course) -> str:
    return pack((9, 6), (0, 2), (mmsi, 30), (altitude, 12), (speed, 10), (0, 1), *_ll(lat, lon), (_tenths(course, 3600), 12),
                (60, 6), (0, 8), (0, 1), (0, 3), (0, 1), (0, 1), (0, 1), (0, 19))


def msg_safety(mmsi, text) -> str:
    n = -(-len(text) // 4) * 4                                         # spaces until the message is whole bytes
    return pack((14, 6), (0, 2), (mmsi, 30), (0, 2), (text.ljust(n), 6 * n))


def msg_position_b(mmsi, lat, lon, speed=None, course=None, heading=None) -> str:
    return pack((18, 6), (0, 2), (mmsi, 30), (0, 8), (_tenths(speed, 1023), 10), (0, 1), *_ll(lat, lon), (_tenths(course, 3600), 12),
                (511 if heading is None else heading, 9), (60, 6), (0, 2), (1, 1), (0, 6), (0, 20))


def msg_static_b(mmsi, part, name="", ship_type=0, callsign="", dim=(0, 0, 0, 0)) -> str:
    if part == "A":
        return pack((24, 6), (0, 2), (mmsi, 30), (0, 2), (name, 120), (0, 8))
    a, b, c, d = dim
    return pack((24, 6), (0, 2), (mmsi, 30), (1, 2), (ship_type, 8), ("SDR", 18), (0, 24), (callsign, 42), (a, 9), (b, 9), (c, 6), (d, 6),
                (1, 4), (0, 2))


def msg_aid(mmsi, lat, lon, name, aid_type, virtual=False, off_position=False) -> str:
    return pack((21, 6), (0, 2), (mmsi, 30), (aid_type, 5), (name[:20], 120), (0, 1), *_ll(lat, lon), (0, 30), (7, 4), (60, 6),
                (off_position, 1), (0, 8), (0, 1), (virtual, 1), (0, 1), (0, 1), (name[20:], max(0, len(name) - 20) * 6))


def msg_long_range(mmsi, lat, lon, speed, course, status=0) -> str:
    return pack((27, 6), (0, 2), (mmsi, 30), (0, 1), (0, 1), (status, 4), *_ll(lat, lon, 600.0, 18), (round(speed), 6), (round(course), 9),
                (0, 1), (0, 1))


# ------------------------------------------------------------------ bursts

@lru_cache(maxsize=256)
def _burst_phase(bits: str, first: int) -> np.ndarray:
    # one more bit at each end: the carrier is already modulated while the power ramps
    return gmsk_phase(nrzi_levels("0" + frame_bits(bits) + "0", first), _SPS).astype(np.float32)


def burst(bits: str, t: np.ndarray, off_hz: float = 0.0, first: int = 1) -> np.ndarray:
    """Complex envelope at the times ``t`` (s) after the start of the burst; 0 outside."""
    ph = _burst_phase(bits, first)
    pos = t * (BAUD * _SPS)
    y = np.exp(1j * (np.interp(pos, np.arange(len(ph)), ph) + 2 * np.pi * off_hz * t))
    return y * np.clip(np.minimum(pos, len(ph) - 1 - pos) / _SPS, 0.0, 1.0)


# ------------------------------------------------------------------ demo traffic

class _Mover:
    """Back and forth along a line of waypoints at a constant speed: position as a function of time."""

    def __init__(self, knots: float, points, start: float = 0.0) -> None:
        self.knots = knots
        self.pts = list(points) + list(points)[-2::-1]
        k = math.cos(math.radians(points[0][0]))
        self.legs = [(math.hypot(b[0] - a[0], (b[1] - a[1]) * k) * 60.0, math.degrees(math.atan2((b[1] - a[1]) * k, b[0] - a[0])) % 360)
                     for a, b in zip(self.pts, self.pts[1:])]           # (nautical miles, course)
        self.total = sum(x for x, _ in self.legs)
        self.start = start * self.total

    def at(self, t: float) -> tuple[float, float, float]:
        s = (self.start + self.knots * t / 3600.0) % self.total
        for i, (n, course) in enumerate(self.legs):
            if s <= n or i == len(self.legs) - 1:
                f = min(1.0, s / n)
                (la, lo), (lb, lm) = self.pts[i], self.pts[i + 1]
                return la + (lb - la) * f, lo + (lm - lo) * f, course
            s -= n


def _demo_schedule() -> list[tuple]:
    """(period in slots, first slot, channel, amplitude, carrier error Hz, function of the time in s -> message bits)."""
    out = []

    def add(period_s, at_s, ch, amp, off, fn, alternate=True):
        p, a = round(period_s / SLOT_S), round(at_s / SLOT_S)
        if alternate:                                                  # like the real ones: A and B in turn
            out.append((2 * p, a, ch, amp, off, fn))
            out.append((2 * p, a + p, "B" if ch == "A" else "A", amp, off, fn))
        else:
            out.append((p, a, ch, amp, off, fn))

    def ship(i, mmsi, name, call, imo, typ, dim, draught, dest, eta, knots, route, start, amp, off, status=0):
        mv = _Mover(knots, route, start)

        def pos(t):
            la, lo, c = mv.at(t)
            return msg_position(mmsi, la, lo, knots, c, round(c) % 360, status, 0, int(t) % 60)
        add(6 if knots > 14 else 10, 0.4 + 0.31 * i, "AB"[i % 2], amp, off, pos)
        add(60, 1.5 + 0.9 * i, "BA"[i % 2], amp, off, lambda t: msg_static(mmsi, name, call, imo, typ, dim, eta, draught, dest))
        return mv
    west = [(35.905, -5.95), (35.93, -5.70), (35.97, -5.50), (36.03, -5.25), (36.06, -4.95)]
    east = [(35.99, -4.95), (35.965, -5.25), (35.925, -5.48), (35.885, -5.70), (35.86, -5.95)]
    ferry = [(36.10, -5.425), (36.02, -5.40), (35.93, -5.33), (35.90, -5.31)]
    ship(0, 224990001, "DEMO ESTRECHO", "EADM1", 9999001, 60, (70, 45, 10, 10), 5.1, "ALGECIRAS", (12, 24, 9, 30), 22.0, ferry, 0.1, 0.16, 250)
    m = ship(1, 636990002, "DEMO ATLANTIC", "D5DM2", 9999002, 71, (210, 90, 20, 25), 13.4, "ROTTERDAM", (12, 28, 6, 0), 16.5, west, 0.2, 0.10, -420)
    add(180, 9.0, "A", 0.10, -420, lambda t: msg_long_range(636990002, *m.at(t)[:2], 16, m.at(t)[2]))
    ship(2, 538990003, "DEMO CRUDE", "V7DM3", 9999003, 80, (240, 90, 30, 30), 15.8, "AUGUSTA", (12, 26, 18, 0), 11.2, east, 0.45, 0.07, 130)
    ship(3, 247990004, "DEMO MARE", "IBDM4", 9999004, 70, (100, 30, 10, 12), 7.2, "TANGER MED", (12, 23, 21, 15), 12.7, west, 0.62, 0.05, 600)
    ship(4, 351990005, "DEMO <B>BULKER</B>", "3EDM5", 9999005, 70, (150, 40, 14, 18), 10.0, "ORDERS & BUNKERS", (0, 0, 24, 60), 0.1,
         [(36.125, -5.405), (36.1252, -5.405)], 0.0, 0.12, -80, 1)
    ship(5, 224990006, "DEMO PESQUERO", "EADM6", 0, 30, (12, 8, 3, 3), 3.0, "TARIFA", (0, 0, 24, 60), 4.6,
         [(35.99, -5.75), (35.95, -5.80), (35.98, -5.88)], 0.3, 0.04, 900, 7)
    sail = _Mover(6.3, [(36.09, -5.33), (36.04, -5.15), (36.10, -5.02)], 0.2)
    add(30, 3.3, "A", 0.05, -700, lambda t: msg_position_b(235990007, *sail.at(t)[:2], 6.3, sail.at(t)[2]))
    add(120, 4.4, "B", 0.05, -700, lambda t: msg_static_b(235990007, "A", "DEMO WINDWARD"))
    add(120, 4.7, "A", 0.05, -700, lambda t: msg_static_b(235990007, "B", "", 36, "MDEM7", (8, 5, 2, 2)))
    plane = _Mover(95, [(36.05, -5.45), (35.95, -5.75), (35.93, -5.40), (36.0, -5.15), (36.05, -5.45)])
    add(10, 5.2, "B", 0.09, 300, lambda t: msg_aircraft(111224008, *plane.at(t)[:2], 300, 95, plane.at(t)[2]))

    def base(t):
        s = int(t)
        return msg_base(2249909, 36.007, -5.605, 2026, 1, 1 + s // 86400 % 28, s // 3600 % 24, s // 60 % 60, s % 60)
    add(10, 0.2, "A", 0.20, 20, base)
    add(120, 6.1, "A", 0.03, 0, lambda t: msg_aid(992249910, 36.07, -5.36, "DEMO BUOY PUNTA CARNERO", 30))
    add(120, 6.9, "B", 0.20, 20, lambda t: msg_aid(992249911, 35.945, -5.56, "DEMO VIRTUAL MARK", 28, virtual=True))
    add(60, 7.7, "A", 0.03, 1100, lambda t: msg_position(972990012, 36.02, -5.48, 0.0, None, None, 15))
    add(60, 8.3, "B", 0.03, 1100, lambda t: msg_safety(972990012, "MOB TEST"))
    return out


class AisDemo:
    def __init__(self) -> None:
        self.schedule = _demo_schedule()

    def render(self, center_hz: float, fs: float, idx: np.ndarray):
        if len(idx) == 0 or not any(abs(f - center_hz) < fs / 2 - 8000 for f in CHANNELS.values()):
            return None
        t0, t1 = float(idx[0]) / fs, float(idx[-1]) / fs
        out = None
        for period, first, ch, amp, off, fn in self.schedule:
            f = CHANNELS[ch] - center_hz
            if abs(f) >= fs / 2 - 8000:
                continue
            n = max(0, math.ceil((t0 / SLOT_S - first - 2.2) / period))     # longest demo message: two slots
            while (first + n * period) * SLOT_S <= t1:
                ts = (first + n * period) * SLOT_S + 0.0005
                n += 1
                bits = fn(ts)
                dur = len(_burst_phase(bits, 1)) / (BAUD * _SPS)
                a, b = np.searchsorted(idx, (ts * fs, (ts + dur) * fs))
                if a >= b:
                    continue
                if out is None:
                    out = np.zeros(len(idx), np.complex64)
                i = idx[a:b]
                carrier = 2 * np.pi * (np.mod(f * i, fs) / fs)
                out[a:b] += (amp * burst(bits, i / fs - ts, off) * np.exp(1j * carrier)).astype(np.complex64)
        return out
