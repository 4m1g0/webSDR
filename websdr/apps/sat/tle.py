"""Orbital element sets from CelesTrak, cached on disk, usable offline.

* Source: ``https://celestrak.org/NORAD/elements/gp.php`` (``GROUP=`` for one request that covers several satellites,
  ``CATNR=`` + ``FORMAT=tle`` for single ones, ``FORMAT=json`` (OMM) as fallback and for 6-digit catalogue numbers,
  which the TLE format cannot hold).
* CelesTrak usage policy: data changes at most every ~2 h and they ask clients not to poll faster.  ``refresh`` therefore
  refuses to touch the network if the last attempt (successful *or* not) is younger than ``MIN_INTERVAL`` (2 h);
  ``due`` becomes true after ``REFRESH_AFTER`` (12 h).  Requests carry ``User-Agent: websdr`` and nothing else.
* Cache: ``~/.cache/websdr/tle/store.json`` (override with ``WEBSDR_TLE_DIR`` or the constructor).  Offline, the cache
  is used as it is and the age of every element set is reported; TLEs can also be pasted/uploaded by the user.
* The network call is a plain blocking function (``urllib``) with a timeout: call ``refresh`` from an executor.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from .orbit import Elements, OrbitError, from_omm, parse_tle, parse_tle_text

log = logging.getLogger("websdr.sat.tle")

BASE_URL = "https://celestrak.org/NORAD/elements/gp.php"
USER_AGENT = "websdr"
MIN_INTERVAL = 2 * 3600.0          # never hit the network more often than this
REFRESH_AFTER = 12 * 3600.0        # automatic refresh when the cache is older
STALE_EPOCH_DAYS = 10.0            # an element set whose epoch is older than this is flagged as stale
TIMEOUT = 15.0
MAX_BYTES = 4 << 20


def default_dir() -> Path:
    env = os.environ.get("WEBSDR_TLE_DIR")
    return Path(env) if env else Path.home() / ".cache" / "websdr" / "tle"


def url_for(group: str | None = None, catnr: int | None = None, fmt: str = "tle") -> str:
    q = {("GROUP" if group else "CATNR"): group if group else str(int(catnr)), "FORMAT": fmt}
    return BASE_URL + "?" + urllib.parse.urlencode(q)


def http_fetch(url: str, timeout: float = TIMEOUT) -> bytes:
    """Blocking GET; raises OSError (incl. URLError/timeouts) on failure."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:            # noqa: S310 (fixed https host)
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise OSError("response too large")
    return data


def _encode(el: Elements, raw: dict) -> dict:
    return {"name": el.name, "epoch": el.epoch, **raw}


class TleStore:
    def __init__(self, cache_dir: str | Path | None = None, fetcher: Callable[[str, float], bytes] | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.dir = Path(cache_dir) if cache_dir else default_dir()
        self.fetcher = fetcher or http_fetch
        self.clock = clock
        self.sets: dict[int, dict] = {}          # catnr -> {"kind":"tle"|"omm", ..., "fetched": ts, "origin": "celestrak"|"user"}
        self.last_attempt = 0.0
        self.last_ok = 0.0
        self.last_error: str | None = None
        self._els: dict[int, Elements] = {}
        self._load()

    # ------------------------------------------------------------------ persistence
    @property
    def path(self) -> Path:
        return self.dir / "store.json"

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        self.last_attempt = float(data.get("last_attempt") or 0.0)
        self.last_ok = float(data.get("last_ok") or 0.0)
        self.last_error = data.get("last_error")
        for k, rec in (data.get("sets") or {}).items():
            try:
                self._els[int(k)] = self._decode(rec)
                self.sets[int(k)] = rec
            except (OrbitError, KeyError, ValueError, TypeError):
                continue

    @staticmethod
    def _decode(rec: dict) -> Elements:
        if rec["kind"] == "tle":
            return parse_tle(rec["l1"], rec["l2"], rec.get("name", ""))
        return from_omm(rec["omm"])

    def _save(self) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".store-")
            with os.fdopen(fd, "w") as f:
                json.dump({"last_attempt": self.last_attempt, "last_ok": self.last_ok, "last_error": self.last_error,
                           "sets": {str(k): v for k, v in self.sets.items()}}, f)
            os.replace(tmp, self.path)
        except OSError as e:
            log.warning("cannot write the TLE cache: %s", e)

    # ------------------------------------------------------------------ queries
    def elements(self, catnr: int) -> Elements | None:
        return self._els.get(int(catnr))

    def age_s(self, catnr: int) -> float | None:
        rec = self.sets.get(int(catnr))
        return None if rec is None else max(0.0, self.clock() - float(rec.get("fetched", 0.0)))

    def due(self, catnrs) -> bool:
        """True when an automatic refresh makes sense: something is missing/old and the polite interval has passed."""
        if self.clock() - self.last_attempt < MIN_INTERVAL:
            return False
        for c in catnrs:
            a = self.age_s(c)
            rec = self.sets.get(int(c))
            if a is None or (a > REFRESH_AFTER and (rec or {}).get("origin") != "user"):
                return True
        return False

    def next_allowed(self) -> float:
        return self.last_attempt + MIN_INTERVAL

    def info(self, catnrs=None) -> dict:
        now = self.clock()
        sats = {}
        for c in (catnrs if catnrs is not None else self.sets):
            el, rec = self._els.get(int(c)), self.sets.get(int(c))
            if el is None or rec is None:
                sats[str(c)] = None
                continue
            ep_age = (now - el.epoch) / 86400.0
            sats[str(c)] = {"name": el.name, "epoch": el.epoch, "epoch_age_days": round(ep_age, 2),
                            "stale": ep_age > STALE_EPOCH_DAYS, "fetched": rec.get("fetched"),
                            "age_h": round(max(0.0, now - float(rec.get("fetched", 0))) / 3600.0, 2),
                            "origin": rec.get("origin"), "format": rec.get("kind")}
        return {"sats": sats, "last_attempt": self.last_attempt or None, "last_ok": self.last_ok or None,
                "last_error": self.last_error, "next_allowed": self.next_allowed() if self.last_attempt else None,
                "min_interval_h": MIN_INTERVAL / 3600.0, "cache": str(self.dir)}

    # ------------------------------------------------------------------ updates
    def _put(self, el: Elements, rec: dict, origin: str, keep_newer: bool = True) -> bool:
        cur = self._els.get(el.catnr)
        if cur is not None and keep_newer and cur.epoch > el.epoch + 1.0:
            return False
        rec = {**rec, "fetched": self.clock(), "origin": origin}
        self._els[el.catnr], self.sets[el.catnr] = el, rec
        return True

    def _put_tle(self, el: Elements, l1: str, l2: str, origin: str) -> bool:
        return self._put(el, {"kind": "tle", "name": el.name, "l1": l1, "l2": l2}, origin)

    def add_text(self, text: str, origin: str = "user") -> list[tuple[int, str]]:
        """Store the element sets found in pasted/uploaded 2LE/3LE (or CelesTrak JSON) text; returns ``[(catnr, name)]``.
        A user-supplied set replaces the cached one only if it is not older."""
        if len(text) > MAX_BYTES:
            raise OrbitError("text too large")
        added: list[tuple[int, str]] = []
        txt = text.strip()
        if txt[:1] in "[{":
            try:
                data = json.loads(txt)
            except ValueError as e:
                raise OrbitError(f"invalid JSON: {e}") from e
            for d in (data if isinstance(data, list) else [data]):
                try:
                    el = from_omm(d)
                except OrbitError:
                    continue
                if self._put(el, {"kind": "omm", "omm": d}, origin):
                    added.append((el.catnr, el.name))
        else:
            lines = [ln.rstrip() for ln in txt.replace("\r", "\n").split("\n") if ln.strip()]
            for i, ln in enumerate(lines):
                if ln.startswith("1 ") and i + 1 < len(lines) and lines[i + 1].startswith("2 "):
                    name = lines[i - 1] if i > 0 and not lines[i - 1][:2] in ("1 ", "2 ") else ""
                    try:
                        el = parse_tle(ln, lines[i + 1], name[2:] if name.startswith("0 ") else name)
                    except OrbitError:
                        continue
                    if self._put_tle(el, ln, lines[i + 1], origin):
                        added.append((el.catnr, el.name))
        if not added:
            raise OrbitError("no valid element sets found (expected 2-line or 3-line TLEs, or CelesTrak JSON)")
        self._save()
        return added

    def _store_response(self, data: bytes, wanted: set[int]) -> set[int]:
        text = data.decode("utf-8", "replace").strip()
        got: set[int] = set()
        if text[:1] in "[{":
            try:
                recs = json.loads(text)
            except ValueError:
                return got
            for d in (recs if isinstance(recs, list) else [recs]):
                try:
                    el = from_omm(d)
                except OrbitError:
                    continue
                if el.catnr in wanted and self._put(el, {"kind": "omm", "omm": d}, "celestrak"):
                    got.add(el.catnr)
        else:
            lines = [ln.rstrip() for ln in text.replace("\r", "\n").split("\n") if ln.strip()]
            for i, ln in enumerate(lines):
                if ln.startswith("1 ") and i + 1 < len(lines) and lines[i + 1].startswith("2 "):
                    name = lines[i - 1] if i > 0 and not lines[i - 1].startswith(("1 ", "2 ")) else ""
                    try:
                        el = parse_tle(ln, lines[i + 1], name[2:] if name.startswith("0 ") else name)
                    except OrbitError:
                        continue
                    if el.catnr in wanted and self._put_tle(el, ln, lines[i + 1], "celestrak"):
                        got.add(el.catnr)
        return got

    def refresh(self, targets: dict[int, str | None], force: bool = False) -> dict:
        """Fetch element sets for ``targets`` = ``{catnr: group or None}`` (blocking).

        One request per distinct group (``GROUP=<g>``) and, for what the groups did not deliver, one ``CATNR`` request
        each (TLE first, JSON when the number does not fit a TLE or the TLE request failed).  Returns
        ``{"ok": [...], "missing": [...], "error": str|None, "skipped": bool}``.  Respects ``MIN_INTERVAL``."""
        now = self.clock()
        if not force and now - self.last_attempt < MIN_INTERVAL:
            wait = int((self.last_attempt + MIN_INTERVAL - now) / 60) + 1
            return {"ok": [], "missing": [], "skipped": True,
                    "error": f"CelesTrak asks for at most one update every 2 h; next one allowed in {wait} min"}
        if force and now - self.last_attempt < 300.0:          # even a manual refresh is never faster than 5 min
            return {"ok": [], "missing": [], "skipped": True, "error": "last update attempt was less than 5 min ago"}
        self.last_attempt = now
        wanted = {int(c) for c in targets}
        got: set[int] = set()
        errors: list[str] = []
        groups = sorted({g for g in targets.values() if g})
        for g in groups:
            members = {c for c, gg in targets.items() if gg == g}
            try:
                got |= self._store_response(self.fetcher(url_for(group=g, fmt="json"), TIMEOUT), members)
            except (OSError, ValueError) as e:
                errors.append(f"group {g}: {e}")
        for c in sorted(wanted - got):
            fmts = ["json", "tle"] if c >= 100000 else ["tle", "json"]
            for fmt in fmts:
                try:
                    if self._store_response(self.fetcher(url_for(catnr=c, fmt=fmt), TIMEOUT), {c}):
                        got.add(c)
                        break
                except (OSError, ValueError) as e:
                    errors.append(f"{c}: {e}")
                    if isinstance(e, (urllib.error.URLError, TimeoutError)) and not isinstance(e, urllib.error.HTTPError):
                        break                              # offline: do not hammer, try nothing else
        missing = sorted(wanted - got)
        if got:
            self.last_ok = now
        self.last_error = None if not errors and not missing else ("; ".join(errors[:3]) or f"not returned: {missing}")
        self._save()
        return {"ok": sorted(got), "missing": missing, "error": self.last_error, "skipped": False}
