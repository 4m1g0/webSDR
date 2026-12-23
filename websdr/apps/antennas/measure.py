"""Field test of antennas: level of a known transmitter, pattern and gain by comparison, and the store of the tests.

Everything is a comparison made with the same transmitter, place, height, cable, receiver and gain, so neither the transmitter power nor
the calibration of the receiver matter.  With one antenna of known gain in the test (a dipole, 2.15 dBi) the others get an absolute gain:
``gain = level - level of the reference + its gain`` (the substitution method).

Angles of the pattern are degrees clockwise seen from above, 0 = the front of the antenna.
"""
from __future__ import annotations

import json
import logging
import math
import os
import secrets
import tempfile
import time
from pathlib import Path

import numpy as np

from .catalogue import _number

log = logging.getLogger("websdr.antennas")
MODES = ("continuous", "bursts")
METHODS = ("turn", "walk")                                                # turn the antenna / walk around it with the transmitter
POSITIONS = (1, 4, 8, 12, 16, 24, 36)
MAX_TESTS, MAX_RUNS = 50, 20
MAX_BW = 250e3
BLOCK_S = 0.005
OMNI_DB = 5.0                                                             # a pattern with less variation than this has no "front"


# ---------------------------------------------------------------- level
def _db(p) -> float:
    return 10 * math.log10(max(float(p), 1e-20))


class LevelMeter:
    """Power inside a channel, and the noise it would have by itself (from the sides), every 5 ms."""

    def __init__(self, fs: float, offset_hz: float, bw_hz: float) -> None:
        self.n = int(fs * BLOCK_S)
        self.win = np.hanning(self.n).astype(np.float32)
        self.scale = 1.0 / (self.n * float((self.win ** 2).sum()))
        f = np.fft.fftfreq(self.n, 1 / fs)
        d = np.abs(f - offset_hz)
        self.inside = np.flatnonzero(d <= bw_hz / 2)
        self.side = np.flatnonzero((d >= 0.75 * bw_hz + 1e3) & (d <= max(2 * bw_hz, 60e3)) & (np.abs(f) < 0.42 * fs) & (np.abs(f) > 10e3))
        self.rest = np.zeros(0, np.complex64)
        self.noises: list[float] = []

    def process(self, iq: np.ndarray) -> list[tuple[float, float, bool]]:
        """-> [(power, noise, clipped)] of every whole block; powers relative to full scale."""
        x = np.concatenate([self.rest, iq]) if len(self.rest) else iq
        k = len(x) // self.n
        self.rest = x[k * self.n:].copy()
        if k == 0:
            return []
        x = x[:k * self.n].reshape(k, self.n)
        p = np.abs(np.fft.fft(x * self.win, axis=1)) ** 2 * self.scale
        clip = ((np.abs(x.real) > 0.99) | (np.abs(x.imag) > 0.99)).mean(axis=1) > 1e-3
        tot = p[:, self.inside].sum(axis=1)
        out = []
        for i, q in enumerate(np.median(p[:, self.side], axis=1) / math.log(2) * len(self.inside)):   # median of an exponential -> mean
            self.noises = self.noises[-199:] + [float(q)]
            out.append((float(tot[i]), float(np.median(self.noises)), bool(clip[i])))
        return out


class Take:
    """One measurement.  ``feed`` blocks until ``result`` is there."""

    def __init__(self, mode: str, seconds: float = 2.0, bursts: int = 3, timeout_s: float = 60.0, skip_s: float = 0.4) -> None:
        self.mode, self.need, self.bursts, self.timeout = mode, int(seconds / BLOCK_S), bursts, int(timeout_s / BLOCK_S)
        self.skip = int(skip_s / BLOCK_S)                                  # what the radio had already received before the button
        self.p: list[float] = []
        self.noise: list[float] = []
        self.clip = 0
        self.runs: list[list[float]] = []                                 # powers of each burst
        self._quiet = 99
        self.result: dict | None = None
        self.started = False

    def progress(self) -> float:
        a = len(self.p)
        return min(1.0, a / self.need if self.mode == "continuous" else max(len(self.runs) / (self.bursts + 1), a / self.timeout))

    def feed(self, blocks) -> None:
        for p, n, clip in blocks:
            if self.result is not None:
                return
            if self.skip > 0:
                self.skip -= 1
                continue
            self.p.append(p)
            self.noise.append(n)
            if self.mode == "continuous":
                self.clip += clip
                if len(self.p) >= self.need:
                    self._continuous()
                continue
            if p > 2.0 * n:
                if self._quiet >= 8:                                      # 40 ms of silence separate two bursts
                    self.runs.append([])
                self._quiet = 0
                self.runs[-1].append(p - n)
                self.clip += clip
            else:
                self._quiet += 1
                if self._quiet == 8 and self.runs and len(self.runs[-1]) < 2:
                    self.runs.pop()                                       # one block alone is a peak of the noise or a click
            if self.runs and len(self.runs[-1]) * BLOCK_S >= 3.0:         # it does not stop: no need to wait for more
                self._bursts()
            elif (len(self.runs) >= self.bursts and self._quiet >= 8) or len(self.p) >= self.timeout:
                self._bursts()

    def _done(self, level, noise, spread, below, n) -> None:
        self.result = {"level_db": round(_db(level), 2), "snr_db": round(_db(level) - _db(noise), 1), "spread_db": round(spread, 2),
                       "below": bool(below), "clipped": self.clip > 0.02 * max(1, len(self.p) if self.mode == "continuous" else sum(map(len, self.runs))),
                       "count": n}

    def _continuous(self) -> None:
        p, noise = np.array(self.p), float(np.median(self.noise))
        s = float(np.median(p)) - noise                                   # median: short messages of others on the channel do not count
        floor = 0.1 * noise                                               # below this the unevenness of the noise decides
        k = 40                                                            # fifths of a second
        parts = p[:len(p) // k * k].reshape(-1, k).mean(axis=1) - noise
        spread = _db(parts.max()) - _db(max(parts.min(), floor)) if s > floor else 0.0
        self._done(max(s, floor), noise, spread, s <= floor, 1)

    def _bursts(self) -> None:
        noise = float(np.median(self.noise))
        levels = []
        for r in self.runs:                                               # the blocks at the ends of a burst are only partly full
            a = np.array(r)
            levels.append(float(np.median(a[a >= np.percentile(a, 90) / 2])))
        if not levels:
            return self._done(2 * noise, noise, 0.0, True, 0)
        self._done(float(np.median(levels)), noise, _db(max(levels)) - _db(min(levels)), False, len(levels))


# ---------------------------------------------------------------- results
def angle_of(test: dict, i: int) -> float:
    a = 360.0 / test["positions"] * i
    return a if test["method"] == "walk" else (-a) % 360.0               # antenna turned right: the signal comes from its left


def run_results(test: dict, run: dict) -> dict:
    n, pts = test["positions"], run["points"]
    got = sorted((angle_of(test, int(i)), p) for i, p in pts.items())
    out = {"points": [{"angle": round(a, 1), "level_db": p["level_db"], "below": p["below"], "clipped": p["clipped"]} for a, p in got],
           "complete": len(pts) == n, "main_db": None, "omni": None, "peak_angle": None, "beam_deg": None, "front_back_db": None,
           "front_back_min": False, "variation_db": None, "drift_db": None, "curve": None, "warnings": []}
    if run.get("check") and "0" in pts:
        out["drift_db"] = round(run["check"]["level_db"] - pts["0"]["level_db"], 2)
    w = out["warnings"]
    if any(p["clipped"] for p in pts.values()):
        w.append("The receiver was overloaded in some position: those levels are too low. Lower the gain or move the transmitter away, in a new test.")
    if out["drift_db"] is not None and abs(out["drift_db"]) > 1.5:
        w.append(f"The first position changed by {out['drift_db']:+.1f} dB when it was repeated: something moved or the transmitter is not stable.")
    if any(p["spread_db"] > 3 and not p["below"] for p in pts.values()):
        w.append("The level moved more than 3 dB within a position: reflections, people nearby, or another transmitter on the channel.")
    if not out["complete"]:
        return out
    if n == 1:
        out["main_db"] = None if pts["0"]["below"] else pts["0"]["level_db"]
        return out
    if all(p["below"] for p in pts.values()):
        w.append("The signal was never above the noise.")
        return out
    ang = np.array([a for a, _ in got])
    lev = np.array([p["level_db"] for _, p in got])
    fine = np.arange(360.0)
    curve = np.interp(fine, np.append(ang, 360.0 + ang[0]), np.append(lev, lev[0]))       # straight lines in dB: nothing is invented between points
    k = int(np.argmax(lev))
    out["variation_db"] = round(float(lev.max() - lev.min()), 1)
    out["omni"] = bool(lev.max() - lev.min() < OMNI_DB)
    out["curve"] = [round(float(v), 2) for v in curve[::5]]
    if out["omni"]:                                                       # the average cancels most of what reflections do
        out["main_db"] = round(_db(np.mean(10 ** (lev / 10))), 2)
        return out
    peak = float(lev[k])
    out["main_db"], out["peak_angle"] = round(peak, 2), round(float(ang[k]), 1)
    back = (float(ang[k]) + 180) % 360
    out["front_back_db"] = round(peak - float(curve[int(round(back)) % 360]), 1)
    near = min(got, key=lambda g: abs((g[0] - back + 180) % 360 - 180))[1]
    out["front_back_min"] = bool(near["below"])
    width = 0
    for s in (1, -1):
        j = next((j for j in range(1, 181) if curve[int(round(ang[k] + s * j)) % 360] < peak - 3), None)
        if j is None:
            return out
        width += j
    if width >= 1.5 * 360 / n:
        out["beam_deg"] = width
    else:
        w.append("The beam is narrower than the steps: use more positions to see its width.")
    return out


def results(test: dict) -> dict:
    """The test as the page gets it: every run with its results, relative to the reference."""
    runs = [{**r, "results": run_results(test, r)} for r in test["runs"]]
    good = [r for r in runs if r["results"]["main_db"] is not None and not any(p["clipped"] for p in r["points"].values())]
    ref = next((r for r in good if r["reference_dbi"] is not None), None)
    base = ref or (good[0] if good else None)
    for r in runs:
        x = r["results"]
        ok = base is not None and r in good
        x["relative_db"] = round(x["main_db"] - base["results"]["main_db"], 1) if ok else None
        x["gain_dbi"] = round(x["main_db"] - ref["results"]["main_db"] + ref["reference_dbi"], 1) if ok and ref else None
    lam = 299_792_458 / test["freq_hz"]
    return {**test, "runs": runs, "reference": ref["id"] if ref else None, "compared_with": base["id"] if base else None,
            "locked": any(r["points"] for r in test["runs"]), "min_distance_m": round(max(10 * lam, 3), 1)}


def to_csv(test: dict) -> str:
    rows = ["antenna,position,angle_deg,level_dbfs,snr_db,spread_db,below_noise,overloaded"]
    for r in test["runs"]:
        name = r["name"].lstrip("=+-@") or "antenna"                      # a spreadsheet must not take it for a formula
        name = '"' + name.replace('"', '""') + '"'
        for i, p in sorted(r["points"].items(), key=lambda x: int(x[0])):
            rows.append(f'{name},{i},{angle_of(test, int(i)):g},{p["level_db"]},{p["snr_db"]},{p["spread_db"]},{int(p["below"])},{int(p["clipped"])}')
    return "\n".join(rows) + "\n"


# ---------------------------------------------------------------- store
def _text(v, what: str, n: int = 60) -> str:
    if not isinstance(v, str):
        raise ValueError(f"{what} must be text")
    v = "".join(c for c in v if c.isprintable()).strip()
    if not v or len(v) > n:
        raise ValueError(f"{what}: between 1 and {n} characters")
    return v


def _pick(v, options, what: str):
    if isinstance(v, bool) or v not in options:
        raise ValueError(f"{what} must be one of " + ", ".join(map(str, options)))
    return v


def _need(v, lo, hi, what: str) -> float:
    v = _number(v, lo, hi, what)
    if v is None:
        raise ValueError(f"{what} is missing")
    return v


SETTINGS = {"name": lambda v: _text(v, "the name"), "freq_hz": lambda v: _need(v, 1e6, 6e9, "the frequency (Hz)"),
            "bw_hz": lambda v: _need(v, 5e3, MAX_BW, "the width (Hz)"), "mode": lambda v: _pick(v, MODES, "the signal"),
            "gain": lambda v: _need(v, 0, 80, "the receiver gain (dB)"), "distance_m": lambda v: _number(v, 0.1, 1e5, "the distance (m)"),
            "positions": lambda v: _pick(v, POSITIONS, "positions"), "method": lambda v: _pick(v, METHODS, "the method")}
DEFAULTS = {"bw_hz": 30e3, "mode": "continuous", "gain": 20.0, "distance_m": None, "positions": 12, "method": "turn"}


def default_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "websdr" / "antenna-tests.json"


class Tests:
    __test__ = False                                                      # not for pytest

    """``path=None`` keeps everything in memory.  Every change is written at once: the battery of a laptop may end in the field."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else None
        self.items: dict[str, dict] = {}
        self.problem: str | None = None
        if self.path is None or not self.path.exists():
            return
        try:
            for t in json.loads(self.path.read_text(encoding="utf-8"))["tests"]:
                results(t)                                                # raises if anything it needs is missing
                for r in t["runs"]:
                    assert isinstance(r["id"], str) and isinstance(r["name"], str)
                self.items[t["id"]] = t
        except Exception as e:                                            # never overwrite what could not be read
            log.warning("cannot read %s: %r", self.path, e)
            keep = self.path.with_name(f"{self.path.name}.damaged-{int(time.time())}")
            try:
                keep.write_bytes(self.path.read_bytes())
                self.problem = f"The file of field tests was damaged; a copy is in {keep.name}."
            except OSError as x:
                self.problem = f"The field tests could not be read: {x.strerror or x}"

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".tests-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"format": "websdr-antenna-tests", "version": 1, "tests": list(self.items.values())}, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get(self, id: str) -> dict:
        return self.items[id]

    def run(self, id: str, rid: str) -> dict:
        r = next((r for r in self.items[id]["runs"] if r["id"] == rid), None)
        if r is None:
            raise KeyError(rid)
        return r

    def list(self) -> list[dict]:
        return [{k: t[k] for k in ("id", "name", "created", "freq_hz")} | {"antennas": [r["name"] for r in t["runs"]]}
                for t in sorted(self.items.values(), key=lambda t: -t["created"])]

    def add(self, raw: dict) -> dict:
        if len(self.items) >= MAX_TESTS:
            raise ValueError(f"at most {MAX_TESTS} tests: delete an old one")
        t = {k: f(raw.get(k, DEFAULTS.get(k))) for k, f in SETTINGS.items()}
        t = {"id": secrets.token_hex(4), "created": time.time(), **t, "runs": []}
        self.items[t["id"]] = t
        self.save()
        return t

    def update(self, id: str, raw: dict) -> dict:
        t = self.items[id]
        new = {k: f(raw[k]) for k, f in SETTINGS.items() if k in raw}
        changed = [k for k in new if new[k] != t[k] and k not in ("name", "distance_m")]
        if changed and any(r["points"] for r in t["runs"]):
            raise ValueError("this test already has measurements, which are only comparable with the same settings: start a new test")
        t.update(new)
        self.save()
        return t

    def remove(self, id: str) -> None:
        del self.items[id]
        self.save()

    def add_run(self, id: str, raw: dict, known=lambda _id: None) -> dict:
        t = self.items[id]
        if len(t["runs"]) >= MAX_RUNS:
            raise ValueError(f"at most {MAX_RUNS} antennas in a test")
        aid = raw.get("antenna_id")
        a = known(aid) if isinstance(aid, str) else None
        r = {"id": secrets.token_hex(4), "name": _text(raw.get("name") or (a or {}).get("name") or "", "the name of the antenna"),
             "antenna_id": a["id"] if a else None, "reference_dbi": _number(raw.get("reference_dbi"), -30, 40, "the gain of the reference (dBi)"),
             "created": time.time(), "points": {}, "check": None}
        t["runs"].append(r)
        self.save()
        return r

    def update_run(self, id: str, rid: str, raw: dict) -> dict:
        r = self.run(id, rid)
        new = {}
        if "name" in raw:
            new["name"] = _text(raw["name"], "the name of the antenna")
        if "reference_dbi" in raw:
            new["reference_dbi"] = _number(raw["reference_dbi"], -30, 40, "the gain of the reference (dBi)")
        r.update(new)
        self.save()
        return r

    def remove_run(self, id: str, rid: str) -> None:
        self.items[id]["runs"].remove(self.run(id, rid))
        self.save()

    def record(self, id: str, rid: str, position: int | str, point: dict) -> None:
        r = self.run(id, rid)
        if position == "check":
            r["check"] = point
        else:
            r["points"][str(position)] = point
            if position == 0:
                r["check"] = None
        self.save()


def demo_gain_db(run: dict, angle: float) -> float:
    """Invented patterns for the demo receivers: a reference is a perfect vertical dipole, the others are small beams."""
    if run["reference_dbi"] is not None:
        return run["reference_dbi"]
    peak = 6.0 + sum(run["name"].encode()) % 5
    n = 10 ** (peak / 10) / 1.6
    c = math.cos(math.radians(angle) / 2) ** 2
    return peak + 10 * math.log10(0.02 + 0.98 * c ** n)
