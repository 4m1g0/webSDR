"""The one place that decides whether a transmission may start.

Nothing here limits band or power.  Instead the user must confirm, explicitly, that they are entitled to transmit:

* inside an **amateur band**: the 'I hold an amateur radio licence' flag must have been ticked once in the settings
  (remembered in ``settings.json``; the callsign is optional);
* on **any other frequency**: the per-session confirmation 'I have checked the legislation of my country and I am allowed
  to transmit on this band' (sent with the start request, remembered per band until the server stops);
* in a **GNSS band** (1164-1300 and 1559-1610 MHz): additionally the 'conducted test' confirmation (cable with attenuation,
  not radiated), sent with every start request, together with the warning that GNSS is a protected band.

Every transmit path calls :meth:`Gate.authorize`.  It returns an :class:`Authorization`, and the transmitter backend refuses to
start without one that covers the frequency range it is asked to emit, so a path that forgets the gate cannot transmit.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

# (low Hz, high Hz, name); the widest allocation found in any ITU region, so a band is recognised anywhere.
AMATEUR_BANDS = [
    (1.8e6, 2.0e6, "160 m"), (3.5e6, 4.0e6, "80 m"), (5.25e6, 5.45e6, "60 m"), (7.0e6, 7.3e6, "40 m"),
    (10.1e6, 10.15e6, "30 m"), (14.0e6, 14.35e6, "20 m"), (18.068e6, 18.168e6, "17 m"), (21.0e6, 21.45e6, "15 m"),
    (24.89e6, 24.99e6, "12 m"), (28.0e6, 29.7e6, "10 m"), (50.0e6, 54.0e6, "6 m"), (70.0e6, 70.5e6, "4 m"),
    (144.0e6, 146.0e6, "2 m"), (430.0e6, 440.0e6, "70 cm"), (1240.0e6, 1300.0e6, "23 cm"), (2300.0e6, 2450.0e6, "13 cm"),
]
GNSS_BANDS = [(1164.0e6, 1300.0e6, "GNSS L5/L2/E5/E6"), (1559.0e6, 1610.0e6, "GNSS L1/E1/B1")]

# Named bands for the per-band remembering of the legislation confirmation; anything else falls in a 10 MHz bucket.
NAMED_BANDS = [
    (26.9e6, 27.4e6, "CB 27 MHz"), (87.5e6, 108.0e6, "FM broadcast"), (118.0e6, 137.0e6, "VHF airband"),
    (156.0e6, 163.0e6, "VHF marine"), (446.0e6, 446.2e6, "PMR446"), (433.05e6, 434.79e6, "ISM 433 MHz"),
    (863.0e6, 870.0e6, "SRD 868 MHz"), (902.0e6, 928.0e6, "ISM 915 MHz"), (2400.0e6, 2483.5e6, "ISM 2.4 GHz"),
    (5725.0e6, 5875.0e6, "ISM 5.8 GHz"),
]
MIN_HZ, MAX_HZ = 1e6, 6e9              # what hackrf_transfer supports without forcing

TEXT_LICENCE = "I hold an amateur radio licence"
TEXT_LEGISLATION = "I have checked the legislation of my country and I am allowed to transmit on this band"
TEXT_CONDUCTED = "Conducted test: connected by cable with attenuation, not radiated"
GNSS_WARNING = ("GNSS is a protected band: radiating on it can interfere with the receivers of third parties over a wide area. "
                "Only transmit into a cable with attenuation, never into an antenna.")


class GateError(Exception):
    """The transmission is not authorised yet.  ``missing`` lists the confirmations still needed."""

    def __init__(self, message: str, missing: list[str]) -> None:
        super().__init__(message)
        self.missing = missing


_ISSUER = object()


@dataclass(frozen=True)
class Authorization:
    """Proof that the gate approved emitting between ``lo_hz`` and ``hi_hz``.  Only :meth:`Gate.authorize` creates one."""
    lo_hz: float
    hi_hz: float
    band: str
    amateur: str | None
    gnss: tuple
    _issuer: object = field(default=None, repr=False, compare=False)

    def covers(self, lo_hz: float, hi_hz: float) -> bool:
        return self._issuer is _ISSUER and self.lo_hz - 1 <= lo_hz and hi_hz <= self.hi_hz + 1


def amateur_band(lo_hz: float, hi_hz: float) -> str | None:
    """Name of the amateur band that contains the whole range, else None."""
    return next((n for a, b, n in AMATEUR_BANDS if a <= lo_hz and hi_hz <= b), None)


def gnss_bands(lo_hz: float, hi_hz: float) -> list[str]:
    """GNSS bands touched by the range."""
    return [n for a, b, n in GNSS_BANDS if lo_hz <= b and hi_hz >= a]


def band_key(lo_hz: float, hi_hz: float) -> str:
    """Key under which the legislation confirmation is remembered for the session."""
    c = (lo_hz + hi_hz) / 2
    for a, b, n in NAMED_BANDS:
        if a <= c <= b:
            return n
    g = gnss_bands(c, c)
    if g:
        return g[0]
    lo = int(c // 10e6) * 10
    return f"{lo}-{lo + 10} MHz"


class Settings:
    """``settings.json`` in the app's data directory: the amateur licence flag and the optional callsign."""

    def __init__(self, path: Path | None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self.data = {"licence": False, "callsign": "", "capture_max_mb": 512, "capture_max_s": 600}
        if self.path and self.path.exists():
            try:
                d = json.loads(self.path.read_text())
                self.data["licence"] = bool(d.get("licence"))
                self.data["callsign"] = str(d.get("callsign") or "")[:20]
                for k in ("capture_max_mb", "capture_max_s"):
                    if isinstance(d.get(k), (int, float)) and not isinstance(d.get(k), bool) and d[k] > 0:
                        self.data[k] = d[k]
            except (OSError, ValueError):
                pass

    def update(self, licence=None, callsign=None, capture_max_mb=None, capture_max_s=None) -> dict:
        with self._lock:
            for k, v, hi in (("capture_max_mb", capture_max_mb, 1_000_000), ("capture_max_s", capture_max_s, 86400 * 7)):
                if v is not None:
                    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= hi:
                        raise ValueError(f"{k} must be a number between 0 and {hi}")
                    self.data[k] = v
            if licence is not None:
                self.data["licence"] = bool(licence)
            if callsign is not None:
                self.data["callsign"] = str(callsign).strip().upper()[:20]
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.data, indent=1))
                os.replace(tmp, self.path)
            return dict(self.data)

    @property
    def licence(self) -> bool:
        return bool(self.data["licence"])


class Gate:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._bands: set[str] = set()          # bands whose legislation confirmation was given in this session

    def describe(self, lo_hz: float, hi_hz: float, ack: dict | None = None) -> dict:
        """What this range needs and what is still missing (does not remember anything)."""
        ack = ack or {}
        lo, hi = float(lo_hz), float(hi_hz)
        if not (MIN_HZ <= lo <= hi <= MAX_HZ):
            raise ValueError(f"frequency must be between {MIN_HZ / 1e6:g} and {MAX_HZ / 1e6:g} MHz")
        am, gn, key = amateur_band(lo, hi), gnss_bands(lo, hi), band_key(lo, hi)
        required, missing, warnings = [], [], []
        if am:
            required.append("licence")
            if not self.settings.licence:
                missing.append("licence")
        else:
            required.append("legislation")
            if not (ack.get("legislation") is True or key in self._bands):
                missing.append("legislation")
        if gn:
            required.append("gnss_conducted")
            warnings.append(GNSS_WARNING)
            if ack.get("gnss_conducted") is not True:
                missing.append("gnss_conducted")
        return {"lo_hz": lo, "hi_hz": hi, "band": key, "amateur": am, "gnss": gn, "required": required, "missing": missing,
                "warnings": warnings, "allowed": not missing,
                "texts": {"licence": TEXT_LICENCE, "legislation": TEXT_LEGISLATION, "gnss_conducted": TEXT_CONDUCTED}}

    def authorize(self, lo_hz: float, hi_hz: float, ack: dict | None = None) -> Authorization:
        """Approve a transmission or raise :class:`GateError` (``ValueError`` for an impossible frequency)."""
        ack = ack if isinstance(ack, dict) else {}
        d = self.describe(lo_hz, hi_hz, ack)
        if d["missing"]:
            raise GateError("confirmation needed: " + ", ".join(d["texts"][m] for m in d["missing"]), d["missing"])
        if "legislation" in d["required"]:
            self._bands.add(d["band"])
        return Authorization(d["lo_hz"], d["hi_hz"], d["band"], d["amateur"], tuple(d["gnss"]), _ISSUER)

    def session_bands(self) -> list[str]:
        return sorted(self._bands)
