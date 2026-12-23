"""SQLite log of the scanner (stdlib only) and the recordings directory.

Layout: ``<base>/scanner.sqlite`` and ``<base>/<YYYY-MM-DD>/<HHMMSS>_<freq>_<mode>.wav``.  ``<base>`` defaults to
``~/.local/share/websdr/scanner`` (``$WEBSDR_SCANNER_DIR`` overrides it; demo mode uses its ``demo/`` subdirectory)."""
from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import struct
import threading
import time
import unicodedata
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tx (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    t_start REAL NOT NULL,              -- epoch seconds
    t_end REAL NOT NULL,
    day TEXT NOT NULL,                  -- local date YYYY-MM-DD
    freq_hz INTEGER NOT NULL,
    mode TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'scan',   -- scan | tetra
    receiver TEXT NOT NULL DEFAULT '',
    duration_s REAL NOT NULL,
    snr_db REAL,
    level_db REAL,
    ctcss_hz REAL,
    rate INTEGER NOT NULL DEFAULT 16000,
    path TEXT NOT NULL DEFAULT '',      -- relative to the base directory ('' = audio deleted)
    bytes INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    text_norm TEXT NOT NULL DEFAULT '', -- lower case, no accents: what text search matches
    confidence REAL,                    -- 0..1, NULL = unknown
    no_speech REAL,                     -- 0..1 probability of "no speech", NULL = unknown
    language TEXT NOT NULL DEFAULT '',
    stt_status TEXT NOT NULL DEFAULT 'pending',
    stt_reason TEXT NOT NULL DEFAULT '',
    stt_ms INTEGER,
    extra TEXT NOT NULL DEFAULT ''      -- JSON (TETRA: group, talker, channel, call_id)
);
CREATE INDEX IF NOT EXISTS tx_t ON tx(t_start);
CREATE INDEX IF NOT EXISTS tx_freq ON tx(freq_hz, t_start);
CREATE INDEX IF NOT EXISTS tx_day ON tx(day);
CREATE INDEX IF NOT EXISTS tx_status ON tx(stt_status);
CREATE INDEX IF NOT EXISTS tx_source ON tx(source, t_start);
"""

COLS = ("id", "t_start", "t_end", "day", "freq_hz", "mode", "label", "source", "receiver", "duration_s", "snr_db", "level_db",
        "ctcss_hz", "rate", "path", "bytes", "text", "confidence", "no_speech", "language", "stt_status", "stt_reason",
        "stt_ms", "extra")
STT_STATES = ("pending", "done", "filtered", "no_speech", "disabled", "unavailable", "dropped", "error")


def normalize(text: str) -> str:
    t = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in t if not unicodedata.combining(c)).casefold()


def default_base(demo: bool = False) -> Path:
    base = Path(os.environ.get("WEBSDR_SCANNER_DIR") or (Path.home() / ".local" / "share" / "websdr" / "scanner"))
    return base / "demo" if demo else base


def local_day(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def parse_day(s: str) -> float | None:
    """Local midnight (epoch) of ``YYYY-MM-DD`` or None."""
    try:
        return time.mktime(time.strptime(s, "%Y-%m-%d"))
    except (TypeError, ValueError):
        return None


class WavWriter:
    """Plain 16-bit mono PCM WAV written incrementally; the header is rewritten every second so a crash leaves a playable file."""

    def __init__(self, path: Path, rate: int) -> None:
        self.path, self.rate, self.n = Path(path), int(rate), 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._f = open(self.path, "wb")
        self._f.write(self._header(0))
        self._since = 0

    def _header(self, n: int) -> bytes:
        data = n * 2
        return (b"RIFF" + struct.pack("<I", 36 + data) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, self.rate, self.rate * 2, 2, 16)
                + b"data" + struct.pack("<I", data))

    def write(self, pcm) -> None:
        if len(pcm) == 0:
            return
        self._f.write(pcm.astype("<i2", copy=False).tobytes())
        self.n += len(pcm)
        self._since += len(pcm)
        if self._since >= self.rate:
            self._patch()

    def _patch(self) -> None:
        pos = self._f.tell()
        self._f.seek(0)
        self._f.write(self._header(self.n))
        self._f.seek(pos)
        self._f.flush()
        self._since = 0

    @property
    def seconds(self) -> float:
        return self.n / self.rate

    def close(self) -> None:
        if not self._f.closed:
            self._patch()
            self._f.close()

    def abort(self) -> None:
        self.close()
        try:
            self.path.unlink()
        except OSError:
            pass


def read_wav(path) -> tuple["np.ndarray", int]:
    """int16 samples and rate of a mono 16-bit WAV written by `WavWriter` (or any PCM16 mono file)."""
    import wave

    import numpy as np
    with wave.open(str(path), "rb") as w:
        rate, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if sw != 2:
        raise ValueError("only 16-bit WAV is supported")
    x = np.frombuffer(raw, dtype="<i2")
    if ch > 1:
        x = x.reshape(-1, ch)[:, 0]
    return x, rate


# rows written without extra data hold '' (not JSON): SQLite's json_extract raises on that, so read them as {}
XJ = "(CASE WHEN json_valid(extra) THEN extra ELSE '{}' END)"


class LogStore:
    def __init__(self, base: Path | str, db_name: str = "scanner.sqlite") -> None:
        self.base = Path(base)
        self.base.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(self.base / db_name), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self._lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.executescript(SCHEMA)
            self.db.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self.db.close()
            except sqlite3.Error:
                pass

    # ---- paths
    def new_path(self, t_start: float, freq_hz: float, mode: str, tag: str = "") -> Path:
        """A free ``<day>/<HHMMSS>_<MHz>_<mode>[_tag].wav`` under the base directory."""
        day = local_day(t_start)
        stem = f"{time.strftime('%H%M%S', time.localtime(t_start))}_{freq_hz / 1e6:.4f}MHz_{mode}" + (f"_{tag}" if tag else "")
        d = self.base / day
        d.mkdir(parents=True, exist_ok=True)
        p, i = d / f"{stem}.wav", 1
        while p.exists():
            i += 1
            p = d / f"{stem}-{i}.wav"
        return p

    def rel(self, p: Path | str) -> str:
        return os.path.relpath(str(p), str(self.base))

    def abs(self, rel: str) -> Path | None:
        """Absolute path of a stored relative path, refusing anything outside the base directory."""
        if not rel:
            return None
        p = (self.base / rel).resolve()
        try:
            p.relative_to(self.base.resolve())
        except ValueError:
            return None
        return p

    # ---- write
    def add(self, **f) -> dict:
        f.setdefault("day", local_day(f["t_start"]))
        f.setdefault("text", "")
        f["text_norm"] = normalize(f["text"])
        if isinstance(f.get("extra"), (dict, list)):
            f["extra"] = json.dumps(f["extra"], ensure_ascii=False)
        keys = [k for k in f if k in COLS or k == "text_norm"]
        with self._lock:
            cur = self.db.execute(f"INSERT INTO tx ({','.join(keys)}) VALUES ({','.join('?' * len(keys))})", [f[k] for k in keys])
            self.db.commit()
            return self.get(cur.lastrowid)

    def update_stt(self, tid: int, *, text: str = "", confidence=None, no_speech=None, language: str = "", status: str,
                   reason: str = "", ms: int | None = None) -> dict | None:
        with self._lock:
            self.db.execute("UPDATE tx SET text=?, text_norm=?, confidence=?, no_speech=?, language=?, stt_status=?, "
                            "stt_reason=?, stt_ms=? WHERE id=?",
                            (text, normalize(text), confidence, no_speech, language, status, reason, ms, tid))
            self.db.commit()
            return self.get(tid)

    def set_status(self, tid: int, status: str, reason: str = "") -> None:
        with self._lock:
            self.db.execute("UPDATE tx SET stt_status=?, stt_reason=? WHERE id=?", (status, reason, tid))
            self.db.commit()

    # ---- read
    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        d = {k: r[k] for k in COLS}
        d["time"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(d["t_start"]))
        try:
            d["extra"] = json.loads(d["extra"]) if d["extra"] else {}
        except ValueError:
            d["extra"] = {}
        return d

    def get(self, tid: int) -> dict | None:
        with self._lock:
            r = self.db.execute("SELECT * FROM tx WHERE id=?", (tid,)).fetchone()
        return self._row(r) if r else None

    @staticmethod
    def _where(flt: dict) -> tuple[str, list]:
        w, a = [], []
        def num(k):
            try:
                return float(flt[k]) if flt.get(k) not in (None, "") else None
            except (TypeError, ValueError):
                return None
        v = num("freq_min")
        if v is not None:
            w.append("freq_hz >= ?"); a.append(int(v))
        v = num("freq_max")
        if v is not None:
            w.append("freq_hz <= ?"); a.append(int(v))
        v = num("freq")
        if v is not None:
            tol = num("tol") if num("tol") is not None else 6250.0
            w.append("freq_hz BETWEEN ? AND ?"); a += [int(v - tol), int(v + tol)]
        t0 = parse_day(flt.get("day_from")) if flt.get("day_from") else None
        t1 = parse_day(flt.get("day_to")) if flt.get("day_to") else None
        if t0 is not None:
            w.append("t_start >= ?"); a.append(t0)
        if t1 is not None:
            w.append("t_start < ?"); a.append(t1 + 86400)
        v = num("since")
        if v is not None:
            w.append("t_start >= ?"); a.append(v)
        if flt.get("q"):
            for tok in normalize(str(flt["q"])).split():
                w.append("text_norm LIKE ? ESCAPE '\\'")
                a.append("%" + tok.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        if flt.get("source"):
            w.append("source = ?"); a.append(str(flt["source"]))
        if flt.get("mode"):
            w.append("mode = ?"); a.append(str(flt["mode"]))
        if flt.get("band"):                                    # scanner band / preset id kept in the row's extra data
            w.append(f"json_extract({XJ}, '$.band') = ?"); a.append(str(flt["band"]))
        if flt.get("channel"):                                  # TETRA timeslot / channel id
            w.append(f"json_extract({XJ}, '$.channel') = ?"); a.append(str(flt["channel"]))
        if flt.get("group") not in (None, ""):                 # TETRA talkgroup (GSSI)
            w.append(f"CAST(json_extract({XJ}, '$.group') AS TEXT) = ?"); a.append(str(flt["group"]))
        if flt.get("status"):
            w.append("stt_status = ?"); a.append(str(flt["status"]))
        if str(flt.get("with_text", "")).lower() in ("1", "true", "yes"):
            w.append("text <> ''")
        v = num("min_conf")
        if v is not None and v > 0:
            w.append("(text = '' OR confidence IS NULL OR confidence >= ?)"); a.append(v)
        v = num("min_duration")
        if v is not None:
            w.append("duration_s >= ?"); a.append(v)
        return (" WHERE " + " AND ".join(w)) if w else "", a

    def query(self, flt: dict | None = None, limit: int = 100, offset: int = 0, order: str = "desc") -> tuple[list[dict], int]:
        flt = flt or {}
        where, args = self._where(flt)
        order = "ASC" if str(order).lower() == "asc" else "DESC"
        with self._lock:
            total = self.db.execute(f"SELECT COUNT(*) FROM tx{where}", args).fetchone()[0]
            rows = self.db.execute(f"SELECT * FROM tx{where} ORDER BY t_start {order}, id {order} LIMIT ? OFFSET ?",
                                   args + [max(1, min(int(limit), 5000)), max(0, int(offset))]).fetchall()
        return [self._row(r) for r in rows], total

    def iter_all(self, flt: dict | None = None):
        where, args = self._where(flt or {})
        with self._lock:
            rows = self.db.execute(f"SELECT * FROM tx{where} ORDER BY t_start ASC, id ASC", args).fetchall()
        for r in rows:
            yield self._row(r)

    def distinct_extra(self, key: str, flt: dict | None = None, limit: int = 200) -> list:
        """Distinct values of ``extra.<key>`` among the rows that match ``flt`` (for filter drop-downs)."""
        if not key.isidentifier():
            return []
        where, args = self._where(flt or {})
        cond = f"json_extract({XJ}, '$.{key}') IS NOT NULL"
        where = (where + " AND " + cond) if where else " WHERE " + cond
        with self._lock:
            rows = self.db.execute(f"SELECT json_extract({XJ}, '$.{key}') AS v, COUNT(*) AS n FROM tx{where} GROUP BY v ORDER BY n DESC LIMIT ?",
                                   args + [limit]).fetchall()
        return [{"value": r["v"], "count": r["n"]} for r in rows]

    def stats(self) -> dict:
        with self._lock:
            r = self.db.execute("SELECT COUNT(*), COALESCE(SUM(bytes),0), COALESCE(SUM(duration_s),0), MIN(t_start) FROM tx").fetchone()
            by = {k: n for k, n in self.db.execute("SELECT stt_status, COUNT(*) FROM tx GROUP BY stt_status").fetchall()}
        return {"count": r[0], "bytes": r[1], "seconds": round(r[2], 1), "oldest": r[3], "by_status": by}

    def pending(self, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT * FROM tx WHERE stt_status IN ('pending','unavailable','dropped') AND path <> '' "
                                   "ORDER BY t_start DESC LIMIT ?", (limit,)).fetchall()
        return [self._row(r) for r in rows]

    # ---- delete / retention
    def delete(self, ids=None, flt: dict | None = None, files: bool = True) -> int:
        with self._lock:
            if ids is not None:
                ids = [int(i) for i in ids]
                rows = [r for i in ids for r in self.db.execute("SELECT id, path FROM tx WHERE id=?", (i,)).fetchall()]
            else:
                where, args = self._where(flt or {})
                rows = self.db.execute(f"SELECT id, path FROM tx{where}", args).fetchall()
            for r in rows:
                if files and r["path"]:
                    p = self.abs(r["path"])
                    if p is not None:
                        try:
                            p.unlink()
                        except OSError:
                            pass
                self.db.execute("DELETE FROM tx WHERE id=?", (r["id"],))
            self.db.commit()
            self._prune_dirs()
        return len(rows)

    def _prune_dirs(self) -> None:
        for d in self.base.iterdir():
            if d.is_dir() and len(d.name) == 10 and d.name[4] == "-":
                try:
                    d.rmdir()                      # only if empty
                except OSError:
                    pass

    def purge(self, days: float = 0, max_bytes: float = 0, now: float | None = None) -> int:
        """Retention: remove rows (and files) older than ``days`` and, oldest first, until the audio fits in ``max_bytes``
        (0 = no limit).  Returns the number of rows removed."""
        now = time.time() if now is None else now
        removed = 0
        if days and days > 0:
            removed += self.delete(ids=[r["id"] for r in self._older(now - days * 86400)])
        if max_bytes and max_bytes > 0:
            with self._lock:
                total = self.db.execute("SELECT COALESCE(SUM(bytes),0) FROM tx").fetchone()[0]
                ids = []
                if total > max_bytes:
                    for r in self.db.execute("SELECT id, bytes FROM tx ORDER BY t_start ASC").fetchall():
                        if total <= max_bytes:
                            break
                        total -= r["bytes"]
                        ids.append(r["id"])
            if ids:
                removed += self.delete(ids=ids)
        return removed

    def _older(self, t: float) -> list[dict]:
        with self._lock:
            return [{"id": r[0]} for r in self.db.execute("SELECT id FROM tx WHERE t_start < ?", (t,)).fetchall()]

    # ---- export
    EXPORT_COLS = ("time", "freq_hz", "mode", "label", "duration_s", "snr_db", "ctcss_hz", "source", "language", "confidence",
                   "text", "stt_status", "path")

    def export_csv(self, flt: dict | None = None) -> str:
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(self.EXPORT_COLS)
        for r in self.iter_all(flt):
            w.writerow([r.get(c, "") if r.get(c) is not None else "" for c in self.EXPORT_COLS])
        return out.getvalue()

    def export_json(self, flt: dict | None = None) -> str:
        return json.dumps(list(self.iter_all(flt)), ensure_ascii=False, indent=1)
