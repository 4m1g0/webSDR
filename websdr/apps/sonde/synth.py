"""Synthetic radiosondes: real modulation of real frames, flying in time-lapse.  Used by the demo receiver and the tests.

``SondeDemo.render(center, fs, idx)`` is a pure function of the sample index: any chunking, any sample rate gives the same signal.
"""
from __future__ import annotations

import functools
import math
import struct

import numpy as np

from . import dfm, rs41
from .dsp import gfsk_phase
from .geo import course, geo_to_ecef, neu_to_ecef
from .tracker import density_ratio, offset

RATE = 48000                             # of the stored phases
LAPSE = 40                               # flight seconds per real second
CYCLE = 250                              # real seconds of a flight, then the next one starts
EPOCH = 1782039600                       # 2026-06-21 11:00 UTC, first (invented) launch


class Flight:
    """Ground, ascent, burst, parachute, landed; position and velocity by interpolation in a table."""

    def __init__(self, lat: float, lon: float, ground: float, burst: float, up: float, seed: float) -> None:
        dt, t, h, la, lo = 10.0, 0.0, ground, lat, lon
        rows, phase = [], 0
        while t < LAPSE * CYCLE + 100:
            if phase == 0 and t >= 480:
                phase = 1
            elif phase == 1 and h >= burst:
                phase = 2
            elif phase == 2 and h <= ground:
                phase = 3
            v = (0.0, up, -5.6 / math.sqrt(density_ratio(h)), 0.0)[phase]
            spd = 3 + 32 * math.exp(-((h - 11500) / 4500) ** 2) + 6 * (h > 18000) * (h - 18000) / 15000
            d = math.radians(70 + seed + 25 * math.sin(h / 7000 + seed))
            vn, ve = (spd * math.cos(d), spd * math.sin(d)) if phase in (1, 2) else (0.0, 0.0)
            rows.append((t, la, lo, h, vn, ve, v))
            la, lo = offset(la, lo, vn * dt, ve * dt)
            h, t = max(ground, h + v * dt), t + dt
        self.table = np.array(rows).T

    def at(self, t: float) -> list[float]:
        return [float(np.interp(t, self.table[0], c)) for c in self.table[1:]]


def weather(h: float) -> tuple[float, float, float]:
    """Temperature (C), humidity (%), pressure (hPa) of the demo atmosphere."""
    t = 24 - 0.0065 * h if h < 11500 else -50.75 - 5 * math.sin((h - 11500) / 3000) if h < 20000 else -53 + 0.0012 * (h - 20000)
    return t, max(2.0, 55 + 30 * math.sin(h / 900) * math.exp(-h / 6000) - h / 260), rs41.standard_pressure(h)


def calibration(freq_hz: float, kind: str = "RS41-SGP", countdown: int | None = None) -> bytes:
    """A calibration table with simple coefficients; ``counts`` below is its inverse."""
    c = bytearray(816)
    k = round((freq_hz - 400e6) / 10e3)
    c[2], c[3] = k % 4 << 6, k // 4
    c[0x15:0x17] = struct.pack("<H", 20506)
    for pos, v in ((61, (750.0, 1100.0)), (69, (0.0, 50.0)), (77, (-243.911, 0.187654, 8.2e-6)), (89, (1.0, 0.0, 0.0)), (117, (40.0, 5.0)),
                   (125, (0.0,) * 6 + (100.0,) + (0.0,) * 35), (293, (-243.911, 0.187654, 8.2e-6)), (305, (1.0, 0.0, 0.0)),
                   (606, tuple(1.0 if i == 4 else 1100.0 if i == 24 else 0.0 for i in rs41._P_ORDER))):
        struct.pack_into(f"<{len(v)}f", c, pos, *v)
    c[0x218:0x218 + 10] = kind.encode().ljust(10, b"\0")
    c[0x320:0x322] = struct.pack("<H", 0xFFFF if countdown is None else countdown)
    return bytes(c)


def counts(t: float, rh: float, p: float) -> list[int]:
    """The twelve frequency counts that ``calibration`` turns into these values."""
    r = (-0.187654 + math.sqrt(0.187654 ** 2 - 4 * 8.2e-6 * (-243.911 - t))) / (2 * 8.2e-6)
    f = round(130000 + (r - 750) * 60000 / 350)
    h = round(400000 + (rh / 100 / 5 + 1) * 40 / 50 * 200000)
    return [f, 130000, 190000, h, 400000, 600000, f, 130000, 190000, round(300000 + 1100 / p * 60000), 300000, 360000]


class SondeDemo:
    """An RS41-SGP and a DFM-09 with different routes."""

    def __init__(self, rs41_hz: float = 402.7e6, dfm_hz: float = 403.41e6) -> None:
        self.rs41_hz, self.dfm_hz = rs41_hz, dfm_hz
        self.f1 = Flight(40.47, -3.58, 630.0, 30800.0, 5.3, 0.0)
        self.f2 = Flight(41.65, -4.74, 700.0, 26500.0, 5.0, 40.0)
        self.cal = calibration(rs41_hz)
        self._a = functools.lru_cache(maxsize=4)(self._rs41)
        self._b = functools.lru_cache(maxsize=12)(self._dfm)

    def state(self, flight: Flight, sec: float) -> tuple[int, float, list[float]]:
        """Flight number, time of flight and [lat, lon, alt, north, east, up] at a real second."""
        n, s = divmod(sec, CYCLE)
        t = s * LAPSE
        return int(n), t, flight.at(t)

    def _rs41(self, sec: int) -> np.ndarray:
        n, t, (lat, lon, h, vn, ve, vu) = self.state(self.f1, sec)
        fr = rs41.make_frame(f"DEMO{n % 3 + 1:04d}", int(t), EPOCH + n * 86400 + t, geo_to_ecef(lat, lon, h), neu_to_ecef(lat, lon, vn, ve, vu),
                             9 + sec % 3, counts(*weather(h)), 0, self.cal, sec % 51, 3.0 - t / 20000)
        return gfsk_phase(rs41.chips(fr) * 2.0 - 1, RATE / rs41.BAUD, rs41.DEVIATION, RATE, 0.5)

    def _dfm(self, i: int) -> np.ndarray:
        """Frame i of 0.224 s: half of the nine packets of a second (1.008 s)."""
        def packet(k):
            sec, no = divmod(k, 9)
            n, t, (lat, lon, h, vn, ve, vu) = self.state(self.f2, sec * 1.008)
            return dfm.packets(int(t), EPOCH + 3600 + n * 86400 + int(t), lat, lon, h, math.hypot(vn, ve), course(vn, ve), vu)[no]
        n, t, st = self.state(self.f2, i * 0.224)
        ch, sn = i % 11, 990001 + n % 3
        tc = weather(st[2])[0]
        x = 1 / (tc + 273.15)
        lo, hi = 0.0, 20.0                                     # ln(R) by bisection
        for _ in range(40):
            m = (lo + hi) / 2
            lo, hi = (m, hi) if dfm.NTC[0] + dfm.NTC[1] * m + dfm.NTC[2] * m * m + dfm.NTC[3] * m ** 3 < x else (lo, m)
        g = 2.0
        meas = {0: g * (math.exp(lo) + 20e3), 1: 5000.0, 2: 5000.0, 3: g * 20e3, 4: g * 220e3}
        half = i // 11 % 2
        conf = {5: 5 << 24 | round((6.1 - t / 20000) * 1000) << 4, 6: 6 << 24 | 29500 << 4,
                10: 0xAC << 20 | (sn >> 16 if half == 0 else sn & 0xFFFF) << 4 | half}.get(ch)
        if conf is None:
            conf = ch << 24 | dfm.to_float24(meas.get(ch, 1000.0 + ch))
        c = dfm.encode_frame(conf, packet(2 * i), packet(2 * i + 1))
        return gfsk_phase(c * 2.0 - 1, RATE / dfm.BAUD, dfm.DEVIATION, RATE, None)

    def render(self, center: float, fs: float, idx: np.ndarray):
        out = None
        for f, amp, make, period in ((self.rs41_hz, 0.035, self._a, 1.0), (self.dfm_hz, 0.02, self._b, 0.224)):
            off = f - center
            if abs(off) > fs / 2 - 8000 or not len(idx):
                continue
            t = idx / fs
            k = np.floor(t / period + 1e-9).astype(np.int64)
            y = np.zeros(len(idx), np.complex64)
            for i in range(int(k[0]), int(k[-1]) + 1):
                a, e = np.searchsorted(k, (i, i + 1))
                ph = make(i)
                pos = (t[a:e] - i * period) * RATE
                on = int(np.searchsorted(pos, len(ph) - 1 if period == 1.0 else len(ph)))
                turns = idx[a:a + on] * (off / fs)
                w = (np.interp(pos[:on], np.arange(len(ph)), ph) + 2 * np.pi * (turns - np.floor(turns))).astype(np.float32)
                y.real[a:a + on], y.imag[a:a + on] = amp * np.cos(w), amp * np.sin(w)
            out = y if out is None else out + y
        return out
