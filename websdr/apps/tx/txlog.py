"""Append-only log of every transmission, in ``<data dir>/transmissions.jsonl``.

A transmission writes one ``start`` line when the transmitter is on the air and one ``stop`` line when it ends; lines are never
rewritten.  ``rows()`` joins them (a start without a stop means the server died while transmitting)."""
from __future__ import annotations

import csv
import io
import json
import threading
import time
from pathlib import Path

FIELDS = ["id", "start", "stop", "duration_s", "frequency_hz", "function", "parameters", "device", "stop_reason", "error"]


def iso(t: float | None) -> str:
    return "" if t is None else time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t))


class TxLog:
    def __init__(self, path: Path | None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._mem: list[dict] = []
        self._next = 1
        for ev in self._read():
            if ev.get("event") == "start":
                self._next = max(self._next, int(ev.get("id", 0)) + 1)

    def _read(self) -> list[dict]:
        if self.path is None:
            return list(self._mem)
        out = []
        try:
            for line in self.path.read_text().splitlines():
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue                      # a torn last line must not hide the rest
        except OSError:
            pass
        return out

    def _append(self, ev: dict) -> None:
        if self.path is None:
            self._mem.append(ev)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, separators=(",", ":")) + "\n")
            f.flush()

    def start(self, freq_hz: float, function: str, params: dict, device: str, t: float | None = None) -> int:
        with self._lock:
            i, self._next = self._next, self._next + 1
            self._append({"event": "start", "id": i, "t": t if t is not None else time.time(), "frequency_hz": freq_hz,
                          "function": function, "parameters": params, "device": device})
            return i

    def stop(self, i: int, reason: str, error: str | None = None, t: float | None = None) -> None:
        with self._lock:
            self._append({"event": "stop", "id": i, "t": t if t is not None else time.time(), "reason": reason, "error": error})

    def rows(self) -> list[dict]:
        rows: dict[int, dict] = {}
        for ev in self._read():
            i = ev.get("id")
            if ev.get("event") == "start":
                rows[i] = {"id": i, "start": ev["t"], "stop": None, "frequency_hz": ev.get("frequency_hz"),
                           "function": ev.get("function"), "parameters": ev.get("parameters") or {},
                           "device": ev.get("device", ""), "stop_reason": None, "error": None}
            elif ev.get("event") == "stop" and i in rows:
                rows[i].update(stop=ev["t"], stop_reason=ev.get("reason"), error=ev.get("error"))
        out = list(rows.values())
        for r in out:
            r["duration_s"] = round(r["stop"] - r["start"], 1) if r["stop"] else None
            if r["stop"] is None:
                r["stop_reason"] = "unknown (no stop recorded)"
        return out

    def csv(self) -> str:
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=FIELDS, lineterminator="\n")
        w.writeheader()
        for r in self.rows():
            w.writerow({"id": r["id"], "start": iso(r["start"]), "stop": iso(r["stop"]), "duration_s": r["duration_s"] or "",
                        "frequency_hz": r["frequency_hz"], "function": r["function"],
                        "parameters": json.dumps(r["parameters"], sort_keys=True), "device": r["device"],
                        "stop_reason": r["stop_reason"], "error": r["error"] or ""})
        return buf.getvalue()
