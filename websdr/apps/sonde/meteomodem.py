"""Meteomodem M10 (Trimble and "M10+" Gtop GPS) and M20: 9600 chips/s Manchester FSK, differential, 16 bit check.

Frame layouts, sensor and serial number formulas are ported from rs1729/RS ``demod/mod/m10mod.c`` and from ``m20mod.c`` of
projecthorus/radiosonde_auto_rx (both GPL-3, zilog80; M20 humidity and pressure there after DF9DQ).
"""
from __future__ import annotations

import functools
import math
import struct
from datetime import datetime, timezone

import numpy as np

from .dfm import steinhart
from .dsp import Modem
from .fec import m10_check
from .geo import course, gps_time

HEADER = "10011001100110010100110010011001"
BAUD, DEVIATION = 9608, 6100.0           # M20 measured 9600.0, M10 9615.3 (8 MHz / 832); the timing loop does the rest
NTC = (1.07303516e-03, 2.41296733e-04, 2.26744154e-06, 6.52855181e-08)        # Shibaura PB5-41E
NTC2 = (4.42606809e-03, -6.58184309e-04, 8.95735557e-05, -2.84347503e-06)
_RS, _RP = (12.1e3, 36.5e3, 475.0e3), (1e20, 330.0e3, 2000.0e3)
WEAK = 12                                # uncertain symbols that are tried the other way round


@functools.lru_cache(maxsize=64)
def _flips(n: int) -> np.ndarray:
    """Change of (computed xor received) check when received symbol i of an n byte frame is inverted: the check is linear."""
    one = []
    for i in range(8 * n):
        f = bytearray(n)
        f[i // 8] = 0x80 >> i % 8
        one.append(m10_check(f[:-2]) ^ (f[-2] << 8 | f[-1]))
    one.append(0)
    return np.array([one[i] ^ one[i + 1] for i in range(8 * n)])               # differential: two bits change


def repair(raw: np.ndarray, rel: np.ndarray) -> tuple[bytes, int] | None:
    """Symbols (0/1) -> frame bytes with a correct check, inverting up to two of the weakest symbols."""
    b = np.packbits(1 ^ raw ^ np.concatenate(([1], raw[:-1]))).tobytes()
    n = len(b)
    s = m10_check(b[:-2]) ^ (b[-2] << 8 | b[-1])
    if s == 0:
        return b, 0
    w = np.argsort(rel)[:WEAK]
    d = _flips(n)[w]
    hit = [w[np.flatnonzero(d == s)[:1]]]
    if not len(hit[0]):
        i, j = np.nonzero(np.triu(d[:, None] ^ d[None, :] == s, 1))
        if not len(i):
            return None
        hit = [w[[i[0], j[0]]]]
    raw = raw.copy()
    raw[hit[0]] ^= 1
    return np.packbits(1 ^ raw ^ np.concatenate(([1], raw[:-1]))).tobytes(), len(hit[0])


def divider_temp(adc: int, scale: int) -> float | None:
    if not 0 < adc < 4095 or scale > 2:
        return None
    x = (4095.0 - adc) / adc - _RS[scale] / _RP[scale]
    t = steinhart(NTC, _RS[scale] / x) if x > 0 else None
    return t if t is not None and -120 < t < 60 else None


def _week(w: int) -> int:
    return w + 1024 if w < 1304 else w


class Meteomodem:
    name = "M10/M20"

    def __init__(self, memory: dict | None = None) -> None:
        pass

    def modem(self, rate: float) -> Modem:
        return Modem(rate, BAUD, DEVIATION, HEADER, 16, self.frame, cpb=2, bt=1.0, side=1, threshold=0.7)

    def frame(self, soft: np.ndarray):
        raw = (soft > 0).astype(np.uint8)
        if len(soft) == 16:
            h = np.packbits(1 ^ raw ^ np.concatenate(([1], raw[:-1])))
            n, usual = int(h[0]), {0x9F: 0x64, 0xAF: 0x64, 0x20: 0x45}.get(int(h[1]), 0)
            if n != usual and not (usual and 0 < n - usual <= 0x40):                      # longer with instrument data
                near = [m for v, m in ((0x649F, 0x64), (0x64AF, 0x64), (0x4520, 0x45)) if ((int(h[0]) << 8 | int(h[1])) ^ v).bit_count() <= 3]
                n = near[0] if near else 0
            return (n + 1) * 8 if n else None
        r = repair(raw, np.abs(soft))
        if r is None:
            return None
        b, fixed = r
        d = decode_m10(b) if b[1] in (0x9F, 0xAF) and b[0] >= 0x64 else decode_m20(b) if b[1] == 0x20 else {}
        if d:
            d["ecc"] = fixed
        return {k: v for k, v in d.items() if v is not None}


def _enu(ve: float, vn: float, vu: float) -> dict:
    return {"speed": math.hypot(ve, vn), "course": course(vn, ve), "climb": vu}


def _valid(lat: float, lon: float, alt: float) -> bool:
    return abs(lat) < 89.9 and abs(lon) <= 180 and (lat, lon) != (0, 0) and -1000 < alt < 60000


def decode_m10(b: bytes) -> dict:
    sn = b[0x5D:0x62]
    w = sn[3] | sn[4] << 8
    out = {"type": "M10", "subtype": "M10+" if b[1] == 0xAF else "M10", "frame": b[0x62],
           "serial": f"M10-{sn[2] >> 4:X}{sn[2] & 15:02d}-{sn[0] & 15:X}-{w >> 13 & 7}{w & 0x1FFF:04d}"}
    if b[1] == 0x9F:                                           # Trimble packet 8F-20, big endian
        ve, vn, vu, tow, la, lo, al = struct.unpack_from(">3h4i", b, 4)
        lat, lon, alt, k = la * 90 / 2 ** 30, lo * 90 / 2 ** 30, al / 1000, 200
        week = _week(b[0x20] << 8 | b[0x21])
        out["sats"] = b[0x1E]
        fix = b[0x1E] >= 3 and not b[0x1D] & 1
        if fix and 0 <= tow < 604800000:
            out["t"] = gps_time(week, tow / 1000)
    else:                                                      # Gtop GPS
        la, lo = struct.unpack_from(">2i", b, 4)
        lat, lon, alt, k, fix = la / 1e6, lo / 1e6, int.from_bytes(b[0x0C:0x0F], "big", signed=True) / 100, 100, True
        ve, vn, vu = struct.unpack_from(">3h", b, 0x0F)
        hms, dmy = int.from_bytes(b[0x15:0x18], "big"), int.from_bytes(b[0x18:0x1B], "big")
        try:
            out["t"] = datetime(2000 + dmy % 100, dmy // 100 % 100, dmy // 10000, hms // 10000, hms // 100 % 100, hms % 100,
                                tzinfo=timezone.utc).timestamp()
        except ValueError:
            fix = False
    if fix and _valid(lat, lon, alt):
        out.update(lat=lat, lon=lon, alt=alt, **_enu(ve / k, vn / k, vu / k))
    t = out["temp"] = divider_temp((b[0x3F] | b[0x40] << 8) - 0xA000, b[0x3E])
    ref, cnt = int.from_bytes(b[0x32:0x35], "little"), int.from_bytes(b[0x35:0x38], "little")
    if ref and t is not None:                                  # capacitive sensor against its 55 % reference; empirical below 0 C
        rh = (cnt / ref - 0.8955) / 0.002
        if t < 0:
            rh -= t / 5.5
        if t < -30:
            rh *= 1 + (-30 - t) / 75
        out["humidity"] = min(100.0, max(0.0, rh))
    out["battery"] = 2.709 * (b[0x45] | b[0x46] << 8) * 2.5 / 1023
    return out


def decode_m20(b: bytes) -> dict:
    v = b[0x12] | b[0x13] << 8 | b[0x14] << 16
    ym = v & 0x7F
    fw = b[0x43] if b[0] >= 0x45 else b[b[0] - 2]
    out = {"type": "M20", "subtype": "M20", "frame": b[0x15],
           "serial": f"M20-{ym // 12}{ym % 12 + 1:02d}-{(v >> 7 & 7) + 1}-{v >> 23}{v >> 10 & 0x1FFF:04d}" if v else None}
    if not v:
        return {}                                              # not programmed: nothing to tell sondes apart
    alt, tow = int.from_bytes(b[8:11], "big") / 100, int.from_bytes(b[0x0F:0x12], "big")
    ve, vn = struct.unpack_from(">2h", b, 0x0B)
    vu, week, la, lo = struct.unpack_from(">hHii", b, 0x18)
    if _valid(la / 1e6, lo / 1e6, alt) and tow < 604800 and week < 4000:
        out.update(t=gps_time(_week(week), tow), lat=la / 1e6, lon=lo / 1e6, alt=alt, **_enu(ve / 100, vn / 100, vu / 100))
    hum, adc, nt = struct.unpack_from("<3H", b, 2)
    out["temp"] = divider_temp(adc & 0xFFF, adc >> 12 if adc < 12288 else 0)
    if 0 < nt < 4095 and hum < 48000:
        tu = 1 / (1 / 298.15 + math.log(22.1e3 / ((4095.0 - nt) / nt) / 2.2e3) / 3650) - 273.15
        x = (hum + 80000.0) * 6.4e8 / ((b[0x2F] | b[0x30] << 8) + 80000.0) * (1 - 5.8e-4 * (tu - 25))
        x = 4.16e9 / x
        x = 10.087 * x ** 3 - 211.62 * x * x + 1388.2 * x - 2797
        if -20 < x < 120:
            out["humidity"] = min(100.0, max(0.0, x))
    p = (b[0x24] << 8 | b[0x25] << 16 | (b[0x16] if 7 <= fw <= 0x20 else 0)) / 4096
    if 0 < p <= 1200:
        out["pressure"] = p
    out["battery"] = b[0x26] * 3.3 / 255
    return out


def chips(frame: bytes) -> np.ndarray:
    """0/1 per chip: header, then the frame (last two bytes are replaced by the check) in differential Manchester."""
    b = bytes(frame[:-2]) + m10_check(frame[:-2]).to_bytes(2, "big")
    bits, last = np.unpackbits(np.frombuffer(b, np.uint8)), 1
    out = [int(c) for c in HEADER]
    for v in bits.tolist():
        last = 1 ^ last ^ v
        out += [1 - last, last]
    return np.array(out, np.uint8)
