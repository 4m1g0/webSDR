"""Orbit mechanics for the satellite app: SGP4 propagator, TLE/OMM parsing, frames, passes, Doppler.

The propagator is the near-earth branch of the SGP4 algorithm as published by Hoots & Roehrich (Spacetrack Report #3)
and revised by Vallado, Crawford, Hujsak & Kelso ("Revisiting Spacetrack Report #3", AIAA 2006-6753) with the WGS-72
constants those reports use.  Reimplemented here in plain Python from the published equations; no third-party code.

Scope and limits
* Near-earth only (orbital period < 225 min): every weather, amateur and ISS target of this app.  Deep-space orbits
  (SDP4, period >= 225 min) raise ``DeepSpaceError`` instead of silently returning a wrong position.
* TEME -> Earth-fixed uses only the Greenwich mean sidereal rotation (no polar motion / nutation / UT1-UTC): a few
  tens of metres, irrelevant for pointing a 137 MHz antenna.  SGP4 itself is good to ~1 km at epoch, growing about
  1-3 km/day, so use TLEs younger than a few days for pass predictions.
"""
from __future__ import annotations

import datetime as _dt
import math
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------------------------------- constants
TWOPI = 2.0 * math.pi
DEG = math.pi / 180.0
C_KMS = 299792.458
# WGS-72 gravity constants (the ones SGP4 was fitted with)
RE = 6378.135
MU = 398600.8
XKE = 60.0 / math.sqrt(RE ** 3 / MU)            # 0.0743669161331734132
J2, J3, J4 = 0.001082616, -0.00000253881, -0.00000165597
J3OJ2 = J3 / J2
# WGS-84 ellipsoid for geodetic conversions
WGS84_A = 6378.137
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)
OMEGA_EARTH = 7.2921150e-5                       # rad/s


class OrbitError(ValueError):
    """Bad element set, or the propagator diverged (decayed orbit, eccentricity out of range, ...)."""


class DeepSpaceError(OrbitError):
    """Period >= 225 min: the SDP4 deep-space terms are not implemented."""


# ---------------------------------------------------------------------------------------------------- elements
@dataclass
class Elements:
    """Mean elements at an epoch (angles in radians, mean motion in rad/min as SGP4 wants it)."""
    name: str
    catnr: int
    epoch: float                    # unix seconds (UTC)
    inclo: float
    nodeo: float
    ecco: float
    argpo: float
    mo: float
    no_kozai: float                 # rad/min
    bstar: float
    source: str = "tle"             # "tle" | "omm"

    @property
    def epoch_dt(self) -> _dt.datetime:
        return _dt.datetime.fromtimestamp(self.epoch, _dt.timezone.utc)

    @property
    def period_min(self) -> float:
        return TWOPI / self.no_kozai


def _checksum(line: str) -> int:
    s = 0
    for ch in line[:68]:
        if ch.isdigit():
            s += int(ch)
        elif ch == "-":
            s += 1
    return s % 10


def _tle_float(txt: str) -> float:
    """Assumed-decimal-point exponent field like ' 28098-4' or '-11606-4'."""
    t = txt.strip()
    if not t:
        return 0.0
    mant, exp = t[:-2], t[-2:]
    sign = -1.0 if mant.startswith("-") else 1.0
    mant = mant.lstrip("+-").strip() or "0"
    return sign * float("0." + mant) * 10.0 ** int(exp)


def epoch_from_tle_fields(yy: int, doy: float) -> float:
    year = 2000 + yy if yy < 57 else 1900 + yy
    base = _dt.datetime(year, 1, 1, tzinfo=_dt.timezone.utc).timestamp()
    return base + (doy - 1.0) * 86400.0


def parse_tle(line1: str, line2: str, name: str = "", verify: bool = True) -> Elements:
    l1, l2 = line1.rstrip("\r\n"), line2.rstrip("\r\n")
    if len(l1) < 69 or len(l2) < 69 or l1[0] != "1" or l2[0] != "2":
        raise OrbitError("not a valid two-line element set")
    if verify:
        for ln in (l1, l2):
            if not ln[68].isdigit() or _checksum(ln) != int(ln[68]):
                raise OrbitError("TLE checksum mismatch")
    try:
        cat1, cat2 = int(l1[2:7]), int(l2[2:7])
        if cat1 != cat2:
            raise OrbitError("TLE lines belong to different objects")
        epoch = epoch_from_tle_fields(int(l1[18:20]), float(l1[20:32]))
        bstar = _tle_float(l1[53:61])
        inc = float(l2[8:16])
        node = float(l2[17:25])
        ecc = float("0." + l2[26:33].strip())
        argp = float(l2[34:42])
        ma = float(l2[43:51])
        n_rev = float(l2[52:63])
    except ValueError as e:
        raise OrbitError(f"unreadable TLE field: {e}") from e
    return Elements(name.strip() or str(cat1), cat1, epoch, inc * DEG, node * DEG, ecc, argp * DEG, ma * DEG,
                    n_rev * TWOPI / 1440.0, bstar)


def parse_tle_text(text: str) -> list[Elements]:
    """Every element set in a 2LE / 3LE text (names optional). Bad sets are skipped."""
    lines = [ln.rstrip() for ln in text.replace("\r", "\n").split("\n") if ln.strip()]
    out: list[Elements] = []
    i = 0
    while i < len(lines):
        if lines[i].startswith("1 ") and i + 1 < len(lines) and lines[i + 1].startswith("2 "):
            name, l1, l2, step = "", lines[i], lines[i + 1], 2
        elif i + 2 < len(lines) and lines[i + 1].startswith("1 ") and lines[i + 2].startswith("2 "):
            name, l1, l2, step = lines[i], lines[i + 1], lines[i + 2], 3
        else:
            i += 1
            continue
        try:
            out.append(parse_tle(l1, l2, name[2:] if name.startswith("0 ") else name))
        except OrbitError:
            pass
        i += step
    return out


def parse_epoch(s: str) -> float:
    """ISO-8601 (CelesTrak OMM 'EPOCH', no time zone = UTC) -> unix seconds."""
    d = _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=_dt.timezone.utc)
    return d.timestamp()


def from_omm(d: dict) -> Elements:
    """CelesTrak/Space-Track OMM JSON record (works for 6-digit catalogue numbers, which have no TLE form)."""
    try:
        return Elements(str(d.get("OBJECT_NAME") or d["NORAD_CAT_ID"]).strip(), int(d["NORAD_CAT_ID"]),
                        parse_epoch(d["EPOCH"]), float(d["INCLINATION"]) * DEG, float(d["RA_OF_ASC_NODE"]) * DEG,
                        float(d["ECCENTRICITY"]), float(d["ARG_OF_PERICENTER"]) * DEG, float(d["MEAN_ANOMALY"]) * DEG,
                        float(d["MEAN_MOTION"]) * TWOPI / 1440.0, float(d.get("BSTAR", 0.0)), source="omm")
    except (KeyError, TypeError, ValueError) as e:
        raise OrbitError(f"bad OMM record: {e}") from e


# ---------------------------------------------------------------------------------------------------- SGP4
class Sgp4:
    """SGP4 near-earth propagator.  ``Sgp4(elements).propagate(tsince_min) -> (r_km, v_kms)`` in the TEME frame."""

    def __init__(self, el: Elements) -> None:
        self.el = el
        ecco, inclo, no = el.ecco, el.inclo, el.no_kozai
        if not 0.0 <= ecco < 1.0 or no <= 0.0:
            raise OrbitError("eccentricity or mean motion out of range")
        self.bstar, self.ecco, self.inclo, self.argpo, self.mo, self.nodeo = el.bstar, ecco, inclo, el.argpo, el.mo, el.nodeo
        x2o3 = 2.0 / 3.0
        ss = 78.0 / RE + 1.0
        qzms2t = ((120.0 - 78.0) / RE) ** 4
        # --- initl: Kozai -> Brouwer mean motion
        eccsq = ecco * ecco
        omeosq = 1.0 - eccsq
        rteosq = math.sqrt(omeosq)
        cosio = math.cos(inclo)
        cosio2 = cosio * cosio
        ak = (XKE / no) ** x2o3
        d1 = 0.75 * J2 * (3.0 * cosio2 - 1.0) / (rteosq * omeosq)
        del_ = d1 / (ak * ak)
        adel = ak * (1.0 - del_ * del_ - del_ * (1.0 / 3.0 + 134.0 * del_ * del_ / 81.0))
        del_ = d1 / (adel * adel)
        no = no / (1.0 + del_)
        ao = (XKE / no) ** x2o3
        sinio = math.sin(inclo)
        po = ao * omeosq
        con42 = 1.0 - 5.0 * cosio2
        con41 = -con42 - cosio2 - cosio2
        posq = po * po
        rp = ao * (1.0 - ecco)
        if TWOPI / no >= 225.0:
            raise DeepSpaceError(f"period {TWOPI / no:.0f} min >= 225 min: deep-space (SDP4) orbits are not supported")
        self.no = no
        # --- sgp4init (near earth)
        self.isimp = rp < 220.0 / RE + 1.0
        sfour, qzms24 = ss, qzms2t
        perige = (rp - 1.0) * RE
        if perige < 156.0:
            sfour = perige - 78.0
            if perige < 98.0:
                sfour = 20.0
            qzms24 = ((120.0 - sfour) / RE) ** 4
            sfour = sfour / RE + 1.0
        pinvsq = 1.0 / posq
        tsi = 1.0 / (ao - sfour)
        eta = ao * ecco * tsi
        etasq = eta * eta
        eeta = ecco * eta
        psisq = abs(1.0 - etasq)
        coef = qzms24 * tsi ** 4
        coef1 = coef / psisq ** 3.5
        cc2 = coef1 * no * (ao * (1.0 + 1.5 * etasq + eeta * (4.0 + etasq))
                            + 0.375 * J2 * tsi / psisq * con41 * (8.0 + 3.0 * etasq * (8.0 + etasq)))
        cc1 = self.bstar * cc2
        cc3 = -2.0 * coef * tsi * J3OJ2 * no * sinio / ecco if ecco > 1.0e-4 else 0.0
        x1mth2 = 1.0 - cosio2
        cc4 = 2.0 * no * coef1 * ao * omeosq * (
            eta * (2.0 + 0.5 * etasq) + ecco * (0.5 + 2.0 * etasq)
            - J2 * tsi / (ao * psisq) * (-3.0 * con41 * (1.0 - 2.0 * eeta + etasq * (1.5 - 0.5 * eeta))
                                         + 0.75 * x1mth2 * (2.0 * etasq - eeta * (1.0 + etasq)) * math.cos(2.0 * self.argpo)))
        cc5 = 2.0 * coef1 * ao * omeosq * (1.0 + 2.75 * (etasq + eeta) + eeta * etasq)
        cosio4 = cosio2 * cosio2
        temp1 = 1.5 * J2 * pinvsq * no
        temp2 = 0.5 * temp1 * J2 * pinvsq
        temp3 = -0.46875 * J4 * pinvsq * pinvsq * no
        self.mdot = (no + 0.5 * temp1 * rteosq * con41 + 0.0625 * temp2 * rteosq * (13.0 - 78.0 * cosio2 + 137.0 * cosio4))
        self.argpdot = (-0.5 * temp1 * con42 + 0.0625 * temp2 * (7.0 - 114.0 * cosio2 + 395.0 * cosio4)
                        + temp3 * (3.0 - 36.0 * cosio2 + 49.0 * cosio4))
        xhdot1 = -temp1 * cosio
        self.nodedot = xhdot1 + (0.5 * temp2 * (4.0 - 19.0 * cosio2) + 2.0 * temp3 * (3.0 - 7.0 * cosio2)) * cosio
        self.omgcof = self.bstar * cc3 * math.cos(self.argpo)
        self.xmcof = -x2o3 * coef * self.bstar / eeta if ecco > 1.0e-4 else 0.0
        self.nodecf = 3.5 * omeosq * xhdot1 * cc1
        self.t2cof = 1.5 * cc1
        denom = (1.0 + cosio) if abs(cosio + 1.0) > 1.5e-12 else 1.5e-12
        self.xlcof = -0.25 * J3OJ2 * sinio * (3.0 + 5.0 * cosio) / denom
        self.aycof = -0.5 * J3OJ2 * sinio
        self.delmo = (1.0 + eta * math.cos(self.mo)) ** 3
        self.sinmao = math.sin(self.mo)
        self.x7thm1 = 7.0 * cosio2 - 1.0
        self.cc1, self.cc4, self.cc5, self.eta = cc1, cc4, cc5, eta
        self.con41, self.x1mth2 = con41, x1mth2
        self.d2 = self.d3 = self.d4 = self.t3cof = self.t4cof = self.t5cof = 0.0
        if not self.isimp:
            cc1sq = cc1 * cc1
            self.d2 = 4.0 * ao * tsi * cc1sq
            temp = self.d2 * tsi * cc1 / 3.0
            self.d3 = (17.0 * ao + sfour) * temp
            self.d4 = 0.5 * temp * ao * tsi * (221.0 * ao + 31.0 * sfour) * cc1
            self.t3cof = self.d2 + 2.0 * cc1sq
            self.t4cof = 0.25 * (3.0 * self.d3 + cc1 * (12.0 * self.d2 + 10.0 * cc1sq))
            self.t5cof = 0.2 * (3.0 * self.d4 + 12.0 * cc1 * self.d3 + 6.0 * self.d2 * self.d2
                                + 15.0 * cc1sq * (2.0 * self.d2 + cc1sq))

    def propagate(self, tsince: float) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        t = tsince
        xmdf = self.mo + self.mdot * t
        argpdf = self.argpo + self.argpdot * t
        nodedf = self.nodeo + self.nodedot * t
        argpm, mm = argpdf, xmdf
        t2 = t * t
        nodem = nodedf + self.nodecf * t2
        tempa = 1.0 - self.cc1 * t
        tempe = self.bstar * self.cc4 * t
        templ = self.t2cof * t2
        if not self.isimp:
            delomg = self.omgcof * t
            delm = self.xmcof * ((1.0 + self.eta * math.cos(xmdf)) ** 3 - self.delmo)
            temp = delomg + delm
            mm = xmdf + temp
            argpm = argpdf - temp
            t3 = t2 * t
            t4 = t3 * t
            tempa = tempa - self.d2 * t2 - self.d3 * t3 - self.d4 * t4
            tempe = tempe + self.bstar * self.cc5 * (math.sin(mm) - self.sinmao)
            templ = templ + self.t3cof * t3 + t4 * (self.t4cof + t * self.t5cof)
        nm = self.no
        am = (XKE / nm) ** (2.0 / 3.0) * tempa * tempa
        nm = XKE / am ** 1.5
        em = self.ecco - tempe
        if em >= 1.0 or em < -0.001 or am < 0.95:
            raise OrbitError("orbit diverged (eccentricity out of range)")
        em = max(em, 1.0e-6)
        mm = mm + self.no * templ
        xlm = mm + argpm + nodem
        nodem %= TWOPI
        argpm %= TWOPI
        xlm %= TWOPI
        mm = (xlm - argpm - nodem) % TWOPI
        sinip, cosip = math.sin(self.inclo), math.cos(self.inclo)
        ep, argpp, nodep, mp = em, argpm, nodem, mm
        axnl = ep * math.cos(argpp)
        temp = 1.0 / (am * (1.0 - ep * ep))
        aynl = ep * math.sin(argpp) + temp * self.aycof
        xl = mp + argpp + nodep + temp * self.xlcof * axnl
        u = (xl - nodep) % TWOPI
        eo1 = u
        for _ in range(10):                        # Kepler's equation in the (axnl, aynl) form
            sineo1, coseo1 = math.sin(eo1), math.cos(eo1)
            tem5 = 1.0 - coseo1 * axnl - sineo1 * aynl
            tem5 = (u - aynl * coseo1 + axnl * sineo1 - eo1) / tem5
            tem5 = max(-0.95, min(0.95, tem5))
            eo1 += tem5
            if abs(tem5) < 1.0e-12:
                break
        sineo1, coseo1 = math.sin(eo1), math.cos(eo1)
        ecose = axnl * coseo1 + aynl * sineo1
        esine = axnl * sineo1 - aynl * coseo1
        el2 = axnl * axnl + aynl * aynl
        pl = am * (1.0 - el2)
        if pl < 0.0:
            raise OrbitError("semi-latus rectum < 0")
        rl = am * (1.0 - ecose)
        rdotl = math.sqrt(am) * esine / rl
        rvdotl = math.sqrt(pl) / rl
        betal = math.sqrt(1.0 - el2)
        temp = esine / (1.0 + betal)
        sinu = am / rl * (sineo1 - aynl - axnl * temp)
        cosu = am / rl * (coseo1 - axnl + aynl * temp)
        su = math.atan2(sinu, cosu)
        sin2u = (cosu + cosu) * sinu
        cos2u = 1.0 - 2.0 * sinu * sinu
        temp = 1.0 / pl
        temp1 = 0.5 * J2 * temp
        temp2 = temp1 * temp
        mrt = rl * (1.0 - 1.5 * temp2 * betal * self.con41) + 0.5 * temp1 * self.x1mth2 * cos2u
        su -= 0.25 * temp2 * self.x7thm1 * sin2u
        xnode = nodep + 1.5 * temp2 * cosip * sin2u
        xinc = self.inclo + 1.5 * temp2 * cosip * sinip * cos2u
        mvt = rdotl - nm * temp1 * self.x1mth2 * sin2u / XKE
        rvdot = rvdotl + nm * temp1 * (self.x1mth2 * cos2u + 1.5 * self.con41) / XKE
        sinsu, cossu = math.sin(su), math.cos(su)
        snod, cnod = math.sin(xnode), math.cos(xnode)
        sini, cosi = math.sin(xinc), math.cos(xinc)
        xmx = -snod * cosi
        xmy = cnod * cosi
        ux, uy, uz = xmx * sinsu + cnod * cossu, xmy * sinsu + snod * cossu, sini * sinsu
        vx, vy, vz = xmx * cossu - cnod * sinsu, xmy * cossu - snod * sinsu, sini * cossu
        if mrt < 1.0:
            raise OrbitError("satellite has decayed")
        mr = mrt * RE
        vk = RE * XKE / 60.0
        return ((mr * ux, mr * uy, mr * uz),
                ((mvt * ux + rvdot * vx) * vk, (mvt * uy + rvdot * vy) * vk, (mvt * uz + rvdot * vz) * vk))

    def at(self, t_unix: float):
        """TEME position/velocity at a unix time."""
        return self.propagate((t_unix - self.el.epoch) / 60.0)


# ---------------------------------------------------------------------------------------------------- frames
def julian_date(t_unix: float) -> float:
    return t_unix / 86400.0 + 2440587.5


def gmst(t_unix: float) -> float:
    """Greenwich mean sidereal time (rad), UT1 ~ UTC."""
    d = julian_date(t_unix) - 2451545.0
    T = d / 36525.0
    deg = 280.46061837 + 360.98564736629 * d + 0.000387933 * T * T - T ** 3 / 38710000.0
    return (deg % 360.0) * DEG


def teme_to_ecef(r, v, t_unix: float):
    """Position (km) and velocity (km/s, relative to the rotating Earth) in the Earth-fixed frame."""
    g = gmst(t_unix)
    c, s = math.cos(g), math.sin(g)
    x, y, z = c * r[0] + s * r[1], -s * r[0] + c * r[1], r[2]
    vx, vy, vz = c * v[0] + s * v[1], -s * v[0] + c * v[1], v[2]
    # v_ecef = R v_teme - omega x r_ecef
    return (x, y, z), (vx + OMEGA_EARTH * y, vy - OMEGA_EARTH * x, vz)


def ecef_to_geodetic(r) -> tuple[float, float, float]:
    """(lat deg, lon deg, altitude km) on the WGS-84 ellipsoid (Bowring iteration)."""
    x, y, z = r
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1.0 - WGS84_E2))
    for _ in range(8):
        sl = math.sin(lat)
        n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sl * sl)
        new = math.atan2(z + WGS84_E2 * n * sl, p)
        if abs(new - lat) < 1e-12:
            lat = new
            break
        lat = new
    sl, cl = math.sin(lat), math.cos(lat)
    n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sl * sl)
    alt = p / cl - n if abs(cl) > 1e-9 else abs(z) / abs(sl) - n * (1.0 - WGS84_E2)
    return lat / DEG, lon / DEG, alt


def geodetic_to_ecef(lat_deg: float, lon_deg: float, alt_km: float = 0.0):
    la, lo = lat_deg * DEG, lon_deg * DEG
    sl, cl = math.sin(la), math.cos(la)
    n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sl * sl)
    return ((n + alt_km) * cl * math.cos(lo), (n + alt_km) * cl * math.sin(lo), (n * (1.0 - WGS84_E2) + alt_km) * sl)


@dataclass
class Observer:
    lat: float
    lon: float
    alt_m: float = 0.0
    _ecef: tuple = field(init=False, repr=False)
    _rot: tuple = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not (-90.0 <= self.lat <= 90.0 and -180.0 <= self.lon <= 360.0):
            raise OrbitError("observer latitude/longitude out of range")
        self._ecef = geodetic_to_ecef(self.lat, self.lon, self.alt_m / 1000.0)
        la, lo = self.lat * DEG, self.lon * DEG
        sl, cl, so, co = math.sin(la), math.cos(la), math.sin(lo), math.cos(lo)
        # rows: south, east, zenith
        self._rot = ((sl * co, sl * so, -cl), (-so, co, 0.0), (cl * co, cl * so, sl))

    def look(self, r_ecef, v_ecef) -> tuple[float, float, float, float]:
        """(azimuth deg from north, elevation deg, range km, range-rate km/s (+ receding)) of an Earth-fixed state."""
        dx, dy, dz = (r_ecef[0] - self._ecef[0], r_ecef[1] - self._ecef[1], r_ecef[2] - self._ecef[2])
        (s0, s1, s2), (e0, e1, e2), (z0, z1, z2) = self._rot
        s, e, z = s0 * dx + s1 * dy + s2 * dz, e0 * dx + e1 * dy + e2 * dz, z0 * dx + z1 * dy + z2 * dz
        rng = math.sqrt(dx * dx + dy * dy + dz * dz)
        az = math.atan2(e, -s) % TWOPI
        el = math.asin(max(-1.0, min(1.0, z / rng)))
        rr = (dx * v_ecef[0] + dy * v_ecef[1] + dz * v_ecef[2]) / rng
        return az / DEG, el / DEG, rng, rr


class Satellite:
    """An element set plus the geometry helpers the app needs."""

    def __init__(self, el: Elements) -> None:
        self.el = el
        self.prop = Sgp4(el)

    @classmethod
    def from_tle(cls, l1: str, l2: str, name: str = "") -> "Satellite":
        return cls(parse_tle(l1, l2, name))

    @property
    def name(self) -> str:
        return self.el.name

    def ecef(self, t: float):
        r, v = self.prop.at(t)
        return teme_to_ecef(r, v, t)

    def subpoint(self, t: float) -> tuple[float, float, float]:
        return ecef_to_geodetic(self.ecef(t)[0])

    def look(self, obs: Observer, t: float) -> tuple[float, float, float, float]:
        r, v = self.ecef(t)
        return obs.look(r, v)

    def elevation(self, obs: Observer, t: float) -> float:
        return self.look(obs, t)[1]

    def ground_track(self, t0: float, t1: float, step: float = 30.0) -> list[tuple[float, float, float]]:
        """[(t, lat, lon)] sub-satellite points; longitude in -180..180."""
        out, t = [], t0
        while t <= t1 + 1e-6:
            lat, lon, _ = self.subpoint(t)
            out.append((t, lat, ((lon + 180.0) % 360.0) - 180.0))
            t += step
        return out

    def footprint_km(self, t: float) -> float:
        """Radius of the visibility circle on the ground (0 deg elevation), km."""
        alt = self.subpoint(t)[2]
        return 6371.0 * math.acos(6371.0 / (6371.0 + alt))


def doppler_hz(freq_hz: float, range_rate_kms: float) -> float:
    """Received frequency of a transmission at ``freq_hz`` when the range changes at ``range_rate_kms`` (+ = receding)."""
    return freq_hz * (1.0 - range_rate_kms / C_KMS)


def doppler_shift_hz(freq_hz: float, range_rate_kms: float) -> float:
    return doppler_hz(freq_hz, range_rate_kms) - freq_hz


# ---------------------------------------------------------------------------------------------------- passes
@dataclass
class Pass:
    catnr: int
    name: str
    aos: float
    tca: float
    los: float
    max_el: float
    aos_az: float
    tca_az: float
    los_az: float
    in_progress: bool = False       # already above the horizon at the start of the window

    @property
    def duration(self) -> float:
        return self.los - self.aos

    def to_dict(self) -> dict:
        return {"catnr": self.catnr, "name": self.name, "aos": self.aos, "tca": self.tca, "los": self.los,
                "max_el": round(self.max_el, 1), "aos_az": round(self.aos_az, 1), "tca_az": round(self.tca_az, 1),
                "los_az": round(self.los_az, 1), "duration": round(self.duration, 1), "in_progress": self.in_progress}


def _refine_crossing(sat: Satellite, obs: Observer, lo: float, hi: float, rising: bool, horizon: float) -> float:
    """Bisection of the time at which the elevation crosses ``horizon`` between lo and hi."""
    for _ in range(30):
        mid = 0.5 * (lo + hi)
        above = sat.elevation(obs, mid) >= horizon
        if above == rising:
            hi = mid
        else:
            lo = mid
        if hi - lo < 0.05:
            break
    return 0.5 * (lo + hi)


def _peak(sat: Satellite, obs: Observer, a: float, b: float) -> tuple[float, float]:
    """Time and elevation of the maximum between a and b (golden-section search; elevation is unimodal in a pass)."""
    g = 0.6180339887498949
    c, d = b - g * (b - a), a + g * (b - a)
    fc, fd = sat.elevation(obs, c), sat.elevation(obs, d)
    for _ in range(40):
        if fc > fd:
            b, d, fd = d, c, fc
            c = b - g * (b - a)
            fc = sat.elevation(obs, c)
        else:
            a, c, fc = c, d, fd
            d = a + g * (b - a)
            fd = sat.elevation(obs, d)
        if b - a < 0.2:
            break
    t = 0.5 * (a + b)
    return t, sat.elevation(obs, t)


def predict_passes(sat: Satellite, obs: Observer, t_start: float, hours: float = 24.0, min_el: float = 0.0,
                   step: float = 30.0) -> list[Pass]:
    """Passes between ``t_start`` and ``t_start + hours`` whose maximum elevation is >= ``min_el`` degrees.
    AOS/LOS are the 0-degree horizon crossings (``in_progress`` when already visible at ``t_start``; a pass still
    visible at the end of the window is closed at the window end)."""
    t_end = t_start + hours * 3600.0
    out: list[Pass] = []
    t = t_start
    el = sat.elevation(obs, t)
    aos: float | None = t_start if el >= 0.0 else None
    was_in_progress = el >= 0.0
    while t < t_end:
        t2 = min(t + step, t_end)
        el2 = sat.elevation(obs, t2)
        if aos is None and el2 >= 0.0 > el:
            aos = _refine_crossing(sat, obs, t, t2, True, 0.0)
            was_in_progress = False
        elif aos is not None and (el2 < 0.0 <= el or (t2 >= t_end and el2 >= 0.0)):
            los = _refine_crossing(sat, obs, t, t2, False, 0.0) if el2 < 0.0 else t_end
            tca, mel = _peak(sat, obs, aos, los)
            if mel >= min_el:
                out.append(Pass(sat.el.catnr, sat.name, aos, tca, los, mel, sat.look(obs, aos)[0],
                                sat.look(obs, tca)[0], sat.look(obs, los)[0], was_in_progress))
            aos = None
            was_in_progress = False
        t, el = t2, el2
    return out


def sky_track(sat: Satellite, obs: Observer, t0: float, t1: float, n: int = 60) -> list[tuple[float, float, float]]:
    """[(t, az, el)] samples of a pass for the polar plot."""
    n = max(2, n)
    out = []
    for i in range(n):
        t = t0 + (t1 - t0) * i / (n - 1)
        az, el, _, _ = sat.look(obs, t)
        out.append((t, az, el))
    return out
