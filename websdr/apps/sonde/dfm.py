"""Graw DFM-06 / DFM-09 / DFM-17 (and PS-15): 2500 chips/s Manchester FSK, 280 bit frames, Hamming (8,4), interleaved.

Packet layout, channel numbering and thermistor coefficients are ported from rs1729/RS ``demod/mod/dfm09mod.c`` (GPL-3, zilog80).
A frame is a 16 bit header, 7 code words of configuration / measurements (one channel: 4 bit number + 24 bit value) and twice
13 code words of position data (48 bits + 4 bit packet number 0..8); packets 0..8 make one position per second.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np

from .dsp import Modem
from .fec import HAMMING, hamming_decode

HEADER_BITS = "0100010111001111"                                # 0x45CF
HEADER = "".join("01" if b == "1" else "10" for b in HEADER_BITS)
BAUD, DEVIATION = 2500, 2700.0
BITS = 264
NTC = (1.09698417e-03, 2.39564629e-04, 2.48821437e-06, 5.84354921e-08)        # EPCOS B57540G0502, ln(ohm)


def _int(nib, a: int, e: int, signed: bool = False) -> int:
    v = 0
    for n in nib[a:e]:
        v = v << 4 | int(n)
    bits = 4 * (e - a)
    return v - (1 << bits) if signed and v >> (bits - 1) else v


def float24(v: int) -> float:
    return (v & 0xFFFFF) / (1 << (v >> 20 & 15))


def steinhart(c, r: float) -> float | None:
    if r <= 0:
        return None
    x = math.log(r)
    return 1 / (c[0] + c[1] * x + c[2] * x * x + c[3] * x ** 3) - 273.15


class Dfm:
    name = "DFM"

    def __init__(self, memory: dict | None = None) -> None:
        self.m: Modem | None = None
        self._reset_conf()
        self.pck: dict[int, list] = {}
        self.minute = self.last_ms = None
        self.sats = 0

    def _reset_conf(self) -> None:
        self.nul = self.top = self.sn_ch = 0
        self.half: dict[int, int] = {}
        self.last_sn = self.serial = None
        self.kind = 0                                          # channel that carries the serial number: 6 DFM-06, 10 DFM-09, 11 DFM-17, ...
        self.meas: dict[int, int] = {}

    def modem(self, rate: float) -> Modem:
        self.m = Modem(rate, BAUD, DEVIATION, HEADER, BITS, self.frame, cpb=2, bt=None, side=1, threshold=0.6)
        return self.m

    def frame(self, soft: np.ndarray):
        out, good = None, False
        for a, n, limit in ((0, 7, 2), (56, 13, 5), (160, 13, 5)):
            nib, bad = hamming_decode(soft[a:a + 8 * n].reshape(8, n).T)
            if bad > limit:                                    # random bits need 1.4 changes per word
                continue
            good = True
            if n == 7:
                self._conf(nib, bad)
            else:
                out = self._data(nib, bad) or out
        return out or ({} if good else None)

    # -------------------------------------------------------- position packets
    def _data(self, nib, bad: int) -> dict | None:
        i = int(nib[12])
        if i > 8:
            return None
        p = None
        if i == 0:                                             # some seconds go without packet 8 (date, hour, minute)
            p, self.pck = self.pck, {0: [nib, bad]}
        else:
            self.pck[i] = [nib, bad]
            if i == 8:
                p, self.pck = self.pck, {}
        if not p or any(k not in p for k in (0, 1, 2, 3, 4)):
            return None
        p0 = p[0][0]
        mode = _int(p0, 4, 6)
        g = lambda k, a, e, s=False: _int(p[k][0], a, e, s)                               # noqa: E731
        if mode <= 2:                                          # DFM-06, DFM-09
            ms, lat, lon, alt = g(1, 8, 12), g(2, 0, 8, True), g(3, 0, 8, True), g(4, 0, 8, True)
            vh, crs, vv = g(2, 8, 12, True), g(3, 8, 12), g(4, 8, 12, True)
        elif mode in (3, 4):                                   # DFM-17: height over sea level
            ms, lat, lon, alt = g(0, 0, 4), g(1, 0, 8, True), g(2, 0, 8, True), g(3, 0, 8, True)
            vh, crs, vv = g(0, 8, 12, True), g(1, 8, 12), g(2, 8, 12, True)
        else:
            return None
        if ms >= 60000:
            return None
        if 8 in p:
            d = "".join(f"{int(v):04b}" for v in p[8][0])
            try:
                self.minute = datetime(int(d[:12], 2), int(d[12:16], 2), int(d[16:21], 2), int(d[21:26], 2), int(d[26:32], 2),
                                       tzinfo=timezone.utc).timestamp()
            except ValueError:
                return None
            self.sats = int(d[32:40], 2)
        elif self.minute is None or self.last_ms is None:
            return None
        elif self.last_ms - ms > 30000:
            self.minute += 60
        self.last_ms = ms
        if self.serial is None:
            return None
        t = self.minute + ms / 1000
        out = {"type": "DFM", "subtype": self._subtype(), "serial": f"DFM-{self.serial}", "frame": _int(p0, 6, 8), "t": t,
               "ecc": sum(b for _, b in p.values())}
        sats = self.sats or (sum(int(v).bit_count() for v in p[1][0][:8]) if mode <= 2 else 0)
        out["sats"] = sats if sats <= 40 else None
        if abs(lat) <= 90e7 and abs(lon) <= 180e7 and (lat or lon) and -1e5 < alt < 6e6:
            out.update(lat=lat / 1e7, lon=lon / 1e7, alt=alt / 100, speed=abs(vh) / 100, course=crs / 100 % 360, climb=vv / 100)
        out.update(self._sensors())
        return {k: v for k, v in out.items() if v is not None}

    # -------------------------------------------------------- configuration channels
    def _conf(self, nib, bad: int) -> None:
        ch, v = int(nib[0]), _int(nib, 1, 7)
        if ch > 4 and not v & 0xFFFFF:
            self.nul = _int(nib, 0, 2)
        if ch > 5 and ch > self.top and bad == 0 and nib[1] == 0xC:
            self.top = ch
        if ch > 5 and (ch == (self.nul >> 4) + 1 or ch == self.top):
            if self.nul & 0x58 == 0x58:                        # DFM-06: six decimal digits
                self._found(f"{v:X}", 6 if ch == 6 else ch)
            elif nib[1] in (0xC, 0x0) and v & 15 < 2:          # two halves of 16 bits
                if self.sn_ch != ch:
                    self.sn_ch, self.half = ch, {}
                self.half[v & 1] = v >> 4 & 0xFFFF
                if len(self.half) == 2:
                    self._found(str(self.half[0] << 16 | self.half[1]), ch)
                    self.half = {}
        if ch <= 8 and bad == 0:
            self.meas[ch] = v

    def _found(self, sn: str, ch: int) -> None:
        """A serial number counts when it is read twice in a row."""
        if sn == self.last_sn and len(sn) >= 5 and sn.isdigit():
            if sn != self.serial:
                self.serial, self.kind, self.meas = sn, ch, {}
        self.last_sn = sn

    def _subtype(self) -> str:
        if self.kind == 10:
            return "DFM-17" if int(self.serial) >= 23000000 and self._inverted() else "DFM-09"
        return {6: "DFM-06", 7: "PS-15", 8: "DFM-06P" if self.nul & 0x58 == 0x58 else "PS-15", 11: "DFM-17",
                12: "DFM-09P" if self._p_layout() else "DFM-17", 13: "DFM-17P"}.get(self.kind, "DFM")

    def _inverted(self) -> bool:
        return self.m is not None and self.m.polarity < 0

    def _p_layout(self) -> bool:                               # sensors with pressure use other channels
        return self.kind == 13 or self.kind == 8 or (self.kind == 12 and float24(self.meas.get(6, 0)) < 220e3)

    def _sensors(self) -> dict:
        need = 9 if self.kind >= 8 else 6
        if self.kind not in (6, 8, 10, 11, 12, 13) or any(k not in self.meas for k in range(need)):
            return {}
        m = {k: float24(v) for k, v in self.meas.items()}
        p = self._p_layout()
        f, f1, f2 = (m[1], m[5], m[6]) if p else (m[0], m[3], m[4])
        rf = 332e3 if self.kind == 13 or (self.kind in (11, 12) and not p) or self._subtype() == "DFM-17" else 220e3
        out = {}
        if f > 0 and f1 > 0 and f2 > 0:
            t = steinhart(NTC, (f - f1) / f2 * rf)
            if t is not None and -120 < t < 80:
                out["temp"] = t
        if self.kind >= 10:
            v = (self.meas[7 if p else 5] >> 4 & 0xFFFF) / 1000
            if 1 < v < 20:
                out["battery"] = v
        return out


# ---------------------------------------------------------------- encoder (tests and demo)

def _nibbles(v: int, n: int) -> list[int]:
    return [v >> 4 * i & 15 for i in range(n - 1, -1, -1)]


def encode_frame(conf: int, d1: list[int], d2: list[int]) -> np.ndarray:
    """560 chips (0/1) from a 28 bit configuration word and two lists of 13 nibbles."""
    bits = [np.array([int(c) for c in HEADER_BITS], np.uint8)]
    for nib in (_nibbles(conf, 7), d1, d2):
        bits.append(HAMMING[nib].T.ravel())
    b = np.concatenate(bits)
    return np.stack((1 - b, b), axis=1).ravel()


def packets(n: int, t: float, lat: float, lon: float, alt: float, vh: float, crs: float, vv: float, sats: int = 9) -> list[list[int]]:
    """The nine position packets of one second (layout of the DFM-09)."""
    d = datetime.fromtimestamp(int(t), timezone.utc)
    w = lambda v, k: _nibbles(round(v) & ((1 << 4 * k) - 1), k)                          # noqa: E731
    date = d.year << 20 | d.month << 16 | d.day << 11 | d.hour << 6 | d.minute
    zero = [0] * 4
    p = [zero + w(2, 2) + w(n & 255, 2) + zero, w((1 << sats) - 1, 8) + w((d.second + t % 1) * 1000, 4), w(lat * 1e7, 8) + w(vh * 100, 4),
         w(lon * 1e7, 8) + w(crs * 100, 4), w(alt * 100, 8) + w(vv * 100, 4), [0] * 12, [0] * 12, [0] * 12, w(date, 8) + w(sats, 2) + [0, 0]]
    return [x + [i] for i, x in enumerate(p)]


def to_float24(v: float) -> int:
    e = 0
    while e < 15 and v * (1 << e + 1) < 0xFFFFF:
        e += 1
    return e << 20 | round(v * (1 << e))
