"""WGS84 and GPS time helpers of the radiosonde decoders, tracker and synthesizer."""
from __future__ import annotations

import math

A, B = 6378137.0, 6356752.31424518
E2, EP2 = 1 - (B / A) ** 2, (A / B) ** 2 - 1
GPS_EPOCH = 315964800                    # 1980-01-06 as Unix time
LEAP = 18                                # GPS - UTC since 2017-01-01


def ecef_to_geo(x: float, y: float, z: float) -> tuple[float, float, float]:
    """ECEF (m) -> latitude, longitude (deg), height over the ellipsoid (m)."""
    p = math.hypot(x, y)
    t = math.atan2(z * A, p * B)
    phi = math.atan2(z + EP2 * B * math.sin(t) ** 3, p - E2 * A * math.cos(t) ** 3)
    r = A / math.sqrt(1 - E2 * math.sin(phi) ** 2)
    h = p / math.cos(phi) - r if abs(phi) < 1.4 else z / math.sin(phi) - r * (1 - E2)
    return math.degrees(phi), math.degrees(math.atan2(y, x)), h


def geo_to_ecef(lat: float, lon: float, h: float) -> tuple[float, float, float]:
    p, q = math.radians(lat), math.radians(lon)
    r = A / math.sqrt(1 - E2 * math.sin(p) ** 2)
    return (r + h) * math.cos(p) * math.cos(q), (r + h) * math.cos(p) * math.sin(q), (r * (1 - E2) + h) * math.sin(p)


def ecef_to_neu(lat: float, lon: float, v) -> tuple[float, float, float]:
    """Rotate an ECEF vector to north, east, up at a place."""
    p, q = math.radians(lat), math.radians(lon)
    sp, cp, sq, cq = math.sin(p), math.cos(p), math.sin(q), math.cos(q)
    return (-v[0] * sp * cq - v[1] * sp * sq + v[2] * cp, -v[0] * sq + v[1] * cq, v[0] * cp * cq + v[1] * cp * sq + v[2] * sp)


def neu_to_ecef(lat: float, lon: float, n: float, e: float, u: float) -> tuple[float, float, float]:
    p, q = math.radians(lat), math.radians(lon)
    sp, cp, sq, cq = math.sin(p), math.cos(p), math.sin(q), math.cos(q)
    return -n * sp * cq - e * sq + u * cp * cq, -n * sp * sq + e * cq + u * cp * sq, n * cp + u * sp


def course(vn: float, ve: float) -> float:
    return math.degrees(math.atan2(ve, vn)) % 360


def gps_time(week: int, tow_s: float) -> float:
    """GPS week and seconds -> Unix time (UTC)."""
    return GPS_EPOCH + week * 604800 + tow_s - LEAP


def look(home: tuple[float, float, float], lat: float, lon: float, alt: float) -> tuple[float, float, float, float]:
    """Ground distance (km, on the sphere), bearing, elevation (deg) and slant range (km) from ``home`` (lat, lon, alt m)."""
    a, b = math.radians(home[0]), math.radians(lat)
    dl = math.radians(lon - home[1])
    s = math.sin((b - a) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(dl / 2) ** 2
    dist = 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(s)))
    h, x = geo_to_ecef(*home), geo_to_ecef(lat, lon, alt)
    n, e, u = ecef_to_neu(home[0], home[1], [p - q for p, q in zip(x, h)])
    slant = math.sqrt(n * n + e * e + u * u)
    return dist, course(n, e), math.degrees(math.asin(u / slant)) if slant else 90.0, slant / 1000
