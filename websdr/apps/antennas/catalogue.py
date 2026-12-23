"""The user's antennas: a small JSON catalogue with validation, atomic writes and import / export."""
from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import tempfile
import time
from pathlib import Path

from .designs import normalise

log = logging.getLogger("websdr.antennas")
MAX_ANTENNAS = 100
FORMAT = "websdr-antennas"
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
POLS = ("vertical", "horizontal", "RHCP", "LHCP", "other")
# key -> (low, high, what); all optional, None = not known
NUMBERS = {"gain_dbi": (-60, 60, "gain"), "cable_m": (0, 1000, "cable length"), "cable_loss_db": (0, 200, "cable loss"),
           "lna_gain_db": (0, 80, "amplifier gain"), "lna_nf_db": (0, 30, "amplifier noise figure")}
TEXTS = {"name": 60, "type": 40, "cable": 40, "notes": 1000}


def default_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "websdr" / "antennas.json"


def _number(v, lo, hi, what):
    if v is None or v == "":
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f"{what} must be a number")
    if not lo <= v <= hi:
        raise ValueError(f"{what} must be between {lo:g} and {hi:g}")
    return v


def clean(raw) -> dict:
    """A validated antenna (without id); ValueError explains what is wrong.  Unknown keys are dropped."""
    if not isinstance(raw, dict):
        raise ValueError("an antenna must be a JSON object")
    out = {}
    for k, n in TEXTS.items():
        v = raw.get(k)
        if v is not None and not isinstance(v, str):
            raise ValueError(f"{k} must be text")
        v = "".join(c for c in v or "" if c.isprintable() or c == "\n").strip()
        if len(v) > n:
            raise ValueError(f"{k} is too long (at most {n} characters)")
        out[k] = v
    if not out["name"]:
        raise ValueError("the antenna needs a name")
    lo, hi = (_number(raw.get(k), 0.001, 10000, "the frequency range (MHz)") for k in ("lo_mhz", "hi_mhz"))
    if lo is None or hi is None:
        raise ValueError("give the usable range in MHz (from and to)")
    if lo >= hi:
        raise ValueError("the range must go from a lower to a higher frequency")
    out["lo_mhz"], out["hi_mhz"] = lo, hi
    pol = raw.get("polarisation", "vertical")
    if not isinstance(pol, str) or pol not in POLS:
        raise ValueError("polarisation must be one of " + ", ".join(POLS))
    out["polarisation"] = pol
    for k, (a, b, what) in NUMBERS.items():
        out[k] = _number(raw.get(k), a, b, what)
    d = raw.get("design")
    if d is not None:
        if not isinstance(d, dict):
            raise ValueError("design must be an object")
        params, _ = normalise(d.get("type"), d.get("freq_hz"), d.get("params"), fill=False)
        out["design"] = {"type": d["type"], "freq_hz": d["freq_hz"], "params": params}
    else:
        out["design"] = None
    return out


class Catalogue:
    """``path=None`` keeps everything in memory (demo mode, tests)."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else None
        self.items: dict[str, dict] = {}
        self.problem: str | None = None
        if self.path is None or not self.path.exists():
            return
        bad = 0
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            entries = data["antennas"]
            if not isinstance(entries, list):
                raise ValueError("no list of antennas")
            for e in entries[:MAX_ANTENNAS]:
                try:
                    i = e.get("id")
                    if not isinstance(i, str) or not ID_RE.fullmatch(i) or i in self.items:
                        raise ValueError("bad id")
                    self.items[i] = {"id": i, **clean(e)}
                except (ValueError, AttributeError) as x:
                    bad += 1
                    log.warning("antenna skipped in %s: %s", self.path, x)
            bad += max(0, len(entries) - MAX_ANTENNAS)
        except (OSError, ValueError, KeyError, TypeError) as e:
            bad = -1
            log.warning("cannot read %s: %s", self.path, e)
        if bad:                                                           # never overwrite what could not be read
            keep = self.path.with_name(f"{self.path.name}.damaged-{int(time.time())}")
            try:
                keep.write_bytes(self.path.read_bytes())
                self.problem = (f"{bad} antenna(s) could not be read" if bad > 0 else "The catalogue file was damaged") + f"; a copy is in {keep.name}."
            except OSError as e:
                self.problem = f"The catalogue could not be read: {e.strerror or e}"

    def list(self) -> list[dict]:
        return sorted(self.items.values(), key=lambda a: (a["name"].lower(), a["id"]))

    def get(self, id: str) -> dict | None:
        return self.items.get(id)

    def _commit(self, items: dict) -> None:
        """Write first, then adopt: a full disk leaves memory and file as they were."""
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".antennas-")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"format": FORMAT, "version": 1, "antennas": list(items.values())}, f, indent=1, ensure_ascii=False)
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        self.items = items

    def _new_id(self, name: str, taken) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:28].strip("-") or "antenna"
        i = slug
        while i in taken:
            i = f"{slug}-{secrets.token_hex(3)}"
        return i

    def add(self, raw) -> dict:
        a = clean(raw)
        if len(self.items) >= MAX_ANTENNAS:
            raise ValueError(f"the catalogue is full ({MAX_ANTENNAS} antennas)")
        i = self._new_id(a["name"], self.items)
        self._commit({**self.items, i: {"id": i, **a}})
        return self.items[i]

    def update(self, id: str, raw) -> dict:
        if id not in self.items:
            raise KeyError(id)
        if not isinstance(raw, dict):
            raise ValueError("an antenna must be a JSON object")
        self._commit({**self.items, id: {"id": id, **clean({**self.items[id], **raw})}})
        return self.items[id]

    def remove(self, id: str) -> None:
        if id not in self.items:
            raise KeyError(id)
        self._commit({k: v for k, v in self.items.items() if k != id})

    def export(self) -> dict:
        return {"format": FORMAT, "version": 1, "antennas": self.list()}

    def load(self, data, replace: bool = False) -> int:
        """Import an exported file, all or nothing.  An antenna with a known id is updated, the rest are added."""
        entries = data.get("antennas") if isinstance(data, dict) else data
        if not isinstance(entries, list):
            raise ValueError("not an antenna catalogue: it needs a list called “antennas”")
        if len(entries) > MAX_ANTENNAS:
            raise ValueError(f"too many antennas (at most {MAX_ANTENNAS})")
        items, seen = {} if replace else dict(self.items), set()
        for n, e in enumerate(entries, 1):
            try:
                a = clean(e)
            except ValueError as x:
                raise ValueError(f"antenna {n}: {x}") from None
            i = e.get("id")
            if not isinstance(i, str) or not ID_RE.fullmatch(i) or i in seen:
                i = self._new_id(a["name"], items)
            seen.add(i)
            items[i] = {"id": i, **a}
        if len(items) > MAX_ANTENNAS:
            raise ValueError(f"the catalogue would exceed {MAX_ANTENNAS} antennas")
        self._commit(items)
        return len(entries)


