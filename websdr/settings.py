"""Small JSON store for what the user decides about the receivers and the tabs (survives a server restart).

``{"receivers": {"rtl:00000042": {"label", "ppm", "reserved", "band", "antenna", "bias"}}, "apps": {"adsb": {"device", "protected"}},
"instances": ["fm-2"], "remotes": ["192.168.1.20:1234"], "mcp": true}``.  Receivers are keyed by kind and serial number (see ``DeviceManager.key``), not by index, because
the index of a dongle changes when others are plugged in or out.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

log = logging.getLogger("websdr.settings")


def default_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "websdr" / "receivers.json"


class Settings:
    """``path=None`` keeps everything in memory (demo mode, tests)."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else None
        raw: dict = {}
        if self.path is not None and self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                raw = loaded if isinstance(loaded, dict) else {}
            except (OSError, ValueError) as e:
                log.warning("cannot read %s: %s (starting with defaults)", self.path, e)
        self.receivers: dict[str, dict] = self._dicts(raw.get("receivers"))
        self.apps: dict[str, dict] = self._dicts(raw.get("apps"))
        self.instances: list[str] = self._strings(raw.get("instances"))
        self.remotes: list[str] = self._strings(raw.get("remotes"))
        self.mcp = raw.get("mcp") is not False                 # AI assistants may use the receivers (docs/mcp.md)

    @staticmethod
    def _strings(v) -> list[str]:
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []

    @staticmethod
    def _dicts(v) -> dict[str, dict]:
        return {k: dict(x) for k, x in v.items() if isinstance(x, dict)} if isinstance(v, dict) else {}

    def save(self) -> None:
        if self.path is None:
            return
        data = {"receivers": self.receivers, "apps": self.apps, "instances": self.instances, "remotes": self.remotes,
                "mcp": self.mcp}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".receivers-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=1)
            os.replace(tmp, self.path)                 # atomic: a crash never leaves half a file
        except OSError as e:
            log.warning("cannot save %s: %s", self.path, e)
