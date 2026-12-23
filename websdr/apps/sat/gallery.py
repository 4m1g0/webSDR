"""Decoded-image gallery: PNG + JSON metadata under ``~/.local/share/websdr/sat/`` (override: ``WEBSDR_SAT_DIR``).

Entries are identified by an id of the form ``20261222-101500-iss-PD120``; every file of an entry (main image, extra
channels, recording) starts with that id.  Metadata never contains the observer's position."""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import threading
from pathlib import Path

import numpy as np

from .png import encode_png

ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")


def default_dir() -> Path:
    env = os.environ.get("WEBSDR_SAT_DIR")
    return Path(env) if env else Path.home() / ".local" / "share" / "websdr" / "sat"


def slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-").lower() or "x"


class Gallery:
    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root) if root else default_dir()
        self._lock = threading.Lock()

    @property
    def rec_dir(self) -> Path:
        return self.root / "recordings"

    def new_id(self, when: float, sat: str, mode: str) -> str:
        base = f"{_dt.datetime.fromtimestamp(when, _dt.timezone.utc):%Y%m%d-%H%M%S}-{slug(sat)}-{slug(mode)}"
        with self._lock:
            n, cand = 1, base
            while (self.root / f"{cand}.json").exists():
                n += 1
                cand = f"{base}-{n}"
        return cand

    def save(self, entry_id: str, image: np.ndarray, meta: dict, extra: dict | None = None) -> dict:
        """Write ``<id>.png`` (+ ``<id>-<name>.png`` for each extra image) and ``<id>.json``; returns the metadata."""
        if not ID_RE.match(entry_id):
            raise ValueError("bad id")
        self.root.mkdir(parents=True, exist_ok=True)
        text = {"Software": "websdr", "Description": f"{meta.get('satellite', '')} {meta.get('mode', '')}".strip()}
        files = [f"{entry_id}.png"]
        (self.root / files[0]).write_bytes(encode_png(image, text))
        for name, arr in (extra or {}).items():
            fn = f"{entry_id}-{slug(name)}.png"
            (self.root / fn).write_bytes(encode_png(arr, text))
            files.append(fn)
        meta = {**meta, "id": entry_id, "files": files, "width": int(image.shape[1]), "height": int(image.shape[0])}
        tmp = self.root / f".{entry_id}.json.tmp"
        tmp.write_text(json.dumps(meta, indent=1, default=_jsonable))
        os.replace(tmp, self.root / f"{entry_id}.json")
        return meta

    def list(self) -> list[dict]:
        out = []
        try:
            files = sorted(self.root.glob("*.json"))
        except OSError:
            return []
        for f in files:
            try:
                m = json.loads(f.read_text())
                if isinstance(m, dict) and ID_RE.match(str(m.get("id", ""))):
                    out.append(m)
            except (OSError, ValueError):
                continue
        out.sort(key=lambda m: m.get("time") or 0, reverse=True)
        return out

    def get(self, entry_id: str) -> dict | None:
        if not ID_RE.match(entry_id):
            return None
        try:
            return json.loads((self.root / f"{entry_id}.json").read_text())
        except (OSError, ValueError):
            return None

    def file(self, name: str) -> Path | None:
        """Path of a gallery file by plain name (no directories), or None."""
        if not ID_RE.match(name) or "/" in name or "\\" in name:
            return None
        p = self.root / name
        return p if p.is_file() else None

    def recording(self, name: str) -> Path | None:
        if not ID_RE.match(name):
            return None
        p = self.rec_dir / name
        return p if p.is_file() else None

    def delete(self, entry_id: str) -> bool:
        m = self.get(entry_id)
        if m is None:
            return False
        names = list(m.get("files") or []) + [f"{entry_id}.json"]
        for n in names:
            if ID_RE.match(n):
                try:
                    (self.root / n).unlink()
                except OSError:
                    pass
        for n in m.get("recordings") or []:
            if ID_RE.match(str(n)):
                try:
                    (self.rec_dir / n).unlink()
                except OSError:
                    pass
        return True


def _jsonable(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)
