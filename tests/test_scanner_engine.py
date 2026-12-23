"""Scanner engine on synthetic receivers: scan -> hit -> hang -> record -> log -> resume, lock-out, priority,
followers, stuck carriers, discovery.  A scenario of N device seconds runs in about N/4 real seconds."""
import numpy as np

from scanner_harness import Rig, station
from websdr.apps.scanner.store import read_wav

F1, F2, F3 = 446006250, 446031250, 446093750


def test_hit_record_hang_resume(tmp_path):
    with Rig(tmp_path, [station(F1, on=3.0, phase=2.0)]) as r:
        assert r.until(lambda: r.eng.counters["tx"] >= 1, 40)
        assert r.until(lambda: not r.eng.sessions, 10)
        w0 = r.eng.counters["windows"]
        assert r.until(lambda: r.eng.counters["windows"] > w0 + 2, 20)          # scanning resumed
        assert r.stt.wait_idle(10)
        rows = r.rows()
        assert len(rows) == 1
        row = rows[0]
        assert row["freq_hz"] == F1 and row["mode"] == "nfm" and row["source"] == "scan"
        # recording boundaries: the transmission lasts 3 s; the hang time (1 s) is not recorded
        assert 2.2 <= row["duration_s"] <= 3.6, row["duration_s"]
        assert row["snr_db"] > 15
        p = r.store.abs(row["path"])
        pcm, rate = read_wav(p)
        assert rate == 16000 and abs(len(pcm) / rate - row["duration_s"]) < 0.05
        assert row["stt_status"] in ("done", "no_speech")
        assert [e["type"] for e in r.events if e["type"].startswith("tx_")][:2] == ["tx_start", "tx_end"]


def test_lockout_and_blips(tmp_path):
    sts = [station(F1, on=3.0, phase=2.0), station(F2, on=3.0, phase=2.0, seed=2), station(F3, on=0.25, phase=9.0, seed=3)]
    with Rig(tmp_path, sts, cfg={"lockout": [F1], "min_tx_s": 0.8}) as r:
        assert r.until(lambda: r.eng.counters["tx"] >= 1, 40)
        r.until(lambda: r.clock() > 14, 20)
        rows = r.rows()
        assert [x["freq_hz"] for x in rows] == [F2]                              # F1 locked out
        assert r.eng.counters["discarded"] >= 1                                  # the 0.25 s blip on F3 is not logged
        assert all(x["freq_hz"] != F3 for x in rows)


def test_priority_channel_preempts_after_hang(tmp_path):
    # A (normal) speaks 2-5 s, then the priority channel B is on 7-11 s: B must be picked up while A is in its hang time
    # or right after it, and A's recording must be saved first.
    sts = [station(F1, on=3.0, phase=2.0), station(F2, on=4.0, phase=7.0, seed=2)]
    cfg = {"channels": [{"freq_hz": F2, "mode": "nfm", "bw_hz": 12500, "priority": True}], "hang_s": 4.0}
    with Rig(tmp_path, sts, cfg=cfg) as r:
        assert r.until(lambda: r.eng.counters["tx"] >= 2, 40)
        rows = r.rows()
        assert [x["freq_hz"] for x in rows[:2]] == [F1, F2]
        assert rows[1]["duration_s"] >= 2.5
        # the first recording ended because of the priority channel (not a full hang time later)
        ends = [e for e in r.events if e["type"] == "tx_end"]
        assert ends[0]["reason"] == "priority channel"


def test_two_receivers_follow_while_scanning(tmp_path):
    sts = [station(F1, on=6.0, phase=2.0), station(F2, on=6.0, phase=3.0, seed=2)]
    with Rig(tmp_path, sts, n_dev=2) as r:
        assert r.until(lambda: len(r.eng.sessions) >= 1, 30)
        w0 = r.eng.counters["windows"]
        assert r.until(lambda: r.eng.counters["windows"] > w0 + 3, 20)         # the scanner keeps scanning during the call
        assert r.until(lambda: r.eng.counters["tx"] >= 2, 40)
        rows = r.rows()
        assert {x["freq_hz"] for x in rows} == {F1, F2}
        assert "demo1" in {x["receiver"] for x in rows}                          # the second receiver followed a call


def test_stuck_carrier_split_and_locked_out(tmp_path):
    cfg = {"max_tx_s": 3.0, "temp_lockout_s": 600.0, "hang_s": 1.0}
    with Rig(tmp_path, [station(F1, on=18.0, period=1000.0, phase=1.0)], cfg=cfg) as r:
        assert r.until(lambda: r.eng.counters["tx"] >= 1, 40)
        r.until(lambda: r.clock() > 15, 30)
        rows = r.rows()
        assert len(rows) == 1 and 2.5 <= rows[0]["duration_s"] <= 3.5          # split at max_tx_s, then locked out
        assert r.eng.logic.is_locked(F1, r.clock())


def test_discovery_mode_finds_and_records(tmp_path):
    cfg = {"scan_mode": "discover", "ranges": [{"start_hz": 446006250, "stop_hz": 446100000, "step_hz": 12500, "mode": "nfm", "label": "PMR"}]}
    with Rig(tmp_path, [station(F2, on=5.0, phase=6.0)], cfg=cfg) as r:
        assert r.until(lambda: r.eng.counters["tx"] >= 1, 60)
        row = r.rows()[0]
        assert row["freq_hz"] == F2 and row["label"] == "PMR" and row["duration_s"] > 2.0
        assert r.eng.counters["sweeps"] >= 5


def test_am_and_ctcss(tmp_path):
    f = 121725000
    cfg = {"ranges": [{"start_hz": 121700000, "stop_hz": 121750000, "step_hz": 25000, "mode": "am", "bw_hz": 10000}]}
    sts = [station(f, on=5.0, phase=2.0, mode="am", amp=0.03, seed=5)]
    with Rig(tmp_path, sts, cfg=cfg) as r:
        assert r.until(lambda: r.eng.counters["tx"] >= 1, 40)
        row = r.rows()[0]
        assert row["mode"] == "am" and row["freq_hz"] == f and row["ctcss_hz"] is None
    sts = [station(F3, on=6.0, phase=2.0, amp=0.03, seed=3, ctcss=88.5)]
    with Rig(tmp_path / "b", sts) as r:
        assert r.until(lambda: r.eng.counters["tx"] >= 1, 40)
        assert r.rows()[0]["ctcss_hz"] == 88.5


def test_skip_leaves_the_transmission_and_does_not_reopen_at_once(tmp_path):
    cfg = {"temp_lockout_s": 600.0, "hang_s": 1.0}
    with Rig(tmp_path, [station(F1, on=60.0, period=1000.0, phase=1.0)], cfg=cfg) as r:
        assert r.until(lambda: any(x["elapsed"] > 2.0 for x in r.eng.sessions.values()), 40)
        r.eng.skip_uids.update(r.eng.sessions)                                  # the "Skip" button
        assert r.until(lambda: not r.eng.sessions and r.eng.counters["tx"] >= 1, 20)
        rows = r.rows()
        assert len(rows) == 1 and rows[0]["duration_s"] < 20                    # the call was cut, what was heard is kept
        assert r.eng.logic.is_locked(F1, r.clock())                             # the same carrier is not re-opened immediately
        assert rows[0]["extra"]["band"] == "custom"                             # custom entries are labelled for the band filter
