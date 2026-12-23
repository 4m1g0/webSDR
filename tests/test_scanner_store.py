"""SQLite log, WAV writer, retention, export."""
import csv
import io
import json
import time
import wave

import numpy as np

from websdr.apps.scanner.store import LogStore, WavWriter, normalize, read_wav


def mk(store, t, f, text="", **k):
    p = store.new_path(t, f, "nfm")
    w = WavWriter(p, 16000)
    w.write((np.sin(np.arange(16000) * 0.1) * 8000).astype("<i2"))
    w.close()
    return store.add(t_start=t, t_end=t + 1, freq_hz=f, mode="nfm", duration_s=1.0, rate=16000, path=store.rel(p),
                     bytes=p.stat().st_size, text=text, **k)


def test_wav_is_plain_pcm16_mono_and_header_survives_crash(tmp_path):
    p = tmp_path / "a" / "x.wav"
    w = WavWriter(p, 8000)
    w.write(np.arange(9000, dtype="<i2"))              # > 1 s: header patched while writing
    with wave.open(str(p), "rb") as r:                 # still valid before close
        assert (r.getnchannels(), r.getsampwidth(), r.getframerate()) == (1, 2, 8000) and r.getnframes() >= 8000
    w.close()
    x, rate = read_wav(p)
    assert rate == 8000 and len(x) == 9000 and x[100] == 100
    w2 = WavWriter(tmp_path / "b.wav", 16000)
    w2.write(np.zeros(10, dtype="<i2"))
    w2.abort()
    assert not (tmp_path / "b.wav").exists()


def test_query_filters_and_indexes(tmp_path):
    s = LogStore(tmp_path)
    t0 = time.mktime((2026, 12, 20, 10, 0, 0, 0, 0, -1))
    mk(s, t0, 446006250, "Unidad dos, cambio", confidence=0.9)
    mk(s, t0 + 86400, 446031250, "Torre de control: autorización", confidence=0.3)
    mk(s, t0 + 2 * 86400, 121725000, "", stt_status="no_speech")
    mk(s, t0 + 3 * 86400, 446006250, "otra vez", source="tetra", confidence=None)
    assert s.query()[1] == 4
    assert [r["freq_hz"] for r in s.query({}, order="asc")[0]] == [446006250, 446031250, 121725000, 446006250]
    assert s.query({"freq": 446006250})[1] == 2
    assert s.query({"freq_min": 446000000, "freq_max": 446020000})[1] == 2
    assert s.query({"q": "AUTORIZACION"})[1] == 1                       # case and accent insensitive
    assert s.query({"q": "unidad cambio"})[1] == 1                      # every word must match
    assert s.query({"q": "100%"})[1] == 0                               # LIKE wildcards are escaped
    assert s.query({"day_from": "2026-12-21", "day_to": "2026-12-22"})[1] == 2
    assert s.query({"source": "tetra"})[1] == 1
    assert s.query({"with_text": "1"})[1] == 3
    assert s.query({"min_conf": "0.5"})[1] == 3                         # the 0.3 row is hidden, rows without text / confidence stay
    rows, total = s.query({}, limit=2, offset=1)
    assert total == 4 and len(rows) == 2
    plan = " ".join(r[3] for r in s.db.execute("EXPLAIN QUERY PLAN SELECT * FROM tx WHERE freq_hz BETWEEN 1 AND 2 ORDER BY t_start"))
    assert "tx_freq" in plan or "tx_t" in plan
    names = {r[1] for r in s.db.execute("PRAGMA index_list(tx)")}
    assert {"tx_t", "tx_freq", "tx_day", "tx_status", "tx_source"} <= names
    st = s.stats()
    assert st["count"] == 4 and st["by_status"]["pending"] == 3


def test_update_delete_retention_and_path_safety(tmp_path):
    s = LogStore(tmp_path)
    now = time.time()
    a = mk(s, now - 40 * 86400, 446006250, "viejo")
    b = mk(s, now - 5 * 86400, 446031250, "reciente")
    c = mk(s, now - 1 * 86400, 446043750, "ultimo")
    r = s.update_stt(c["id"], text="Ñandú vuela", confidence=0.8, no_speech=0.1, language="es", status="done", ms=1200)
    assert r["text"] == "Ñandú vuela" and r["stt_ms"] == 1200 and s.query({"q": "nandu"})[1] == 1
    assert s.purge(days=30, now=now) == 1                                # older than the retention limit
    assert s.get(a["id"]) is None and not s.abs(a["path"]).exists()
    size = s.stats()["bytes"]
    assert s.purge(max_bytes=size - 1, now=now) == 1                     # over the size limit: the oldest goes
    assert s.get(b["id"]) is None and s.get(c["id"]) is not None
    assert s.abs("../../etc/passwd") is None and s.abs("") is None
    assert s.delete(ids=[c["id"]]) == 1 and s.stats()["count"] == 0
    assert not [d for d in tmp_path.iterdir() if d.is_dir()]             # empty day directories are removed


def test_new_path_layout_and_export(tmp_path):
    s = LogStore(tmp_path)
    t = time.mktime((2026, 12, 22, 19, 5, 7, 0, 0, -1))
    p1, p2 = s.new_path(t, 446006250, "nfm"), None
    assert p1.parent.name == "2026-12-22" and p1.name == "190507_446.0063MHz_nfm.wav"
    p1.write_bytes(b"x")
    assert s.new_path(t, 446006250, "nfm").name.endswith("-2.wav")       # never overwrites
    mk(s, t, 446006250, "hola, \"mundo\"", confidence=0.7, label="PMR")
    rows = list(csv.DictReader(io.StringIO(s.export_csv())))
    assert rows[0]["text"] == 'hola, "mundo"' and rows[0]["freq_hz"] == "446006250" and rows[0]["time"].startswith("2026-12-22 19:05")
    j = json.loads(s.export_json({"q": "mundo"}))
    assert len(j) == 1 and j[0]["label"] == "PMR" and json.loads(s.export_json({"q": "zzz"})) == []
    assert normalize("Árbol Ñu") == "arbol nu"


def test_rows_without_extra_do_not_break_filters(tmp_path):
    s = LogStore(tmp_path / "x.sqlite")
    s.db.execute("INSERT INTO tx (t_start, t_end, day, freq_hz, mode, duration_s, extra) VALUES (1, 2, '2026-01-01', 446000000, 'nfm', 1.0, '')")        # an older / bare row: extra is not JSON
    s.db.commit()
    assert s.distinct_extra("band") == []
    assert s.query({"band": "pmr"})[1] == 0 and s.query({"group": "1"})[1] == 0
