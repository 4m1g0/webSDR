"""Scan state machine (no I/O, scripted measurements), channel plan and configuration."""
import pytest

from websdr.apps.scanner import channels as ch
from websdr.apps.scanner.logic import Gate, ScanLogic, plan_windows

FS = 1024000


def chans(freqs, **k):
    return [ch.Channel(int(f), "nfm", 12500.0, **k) for f in freqs]


def test_expand_ranges_dedup_lockout_and_wfm():
    cfg = ch.clean_config({"presets": {}, "ranges": [{"start_hz": 446006250, "stop_hz": 446093750, "step_hz": 12500, "mode": "nfm", "label": "PMR"},
                                      {"start_hz": 100000000, "stop_hz": 100400000, "step_hz": 200000, "mode": "wfm"}],
                           "channels": [{"freq_hz": 446006250, "mode": "am", "label": "special", "priority": True}]})
    out = ch.expand(cfg)
    assert [c.freq_hz for c in out][:3] == [446006250, 446018750, 446031250] and len(out) == 8        # WFM off by default
    first = out[0]
    assert first.mode == "am" and first.priority and first.label == "special"                        # single channel wins
    assert len(ch.expand(ch.clean_config({"allow_wfm": True}, cfg))) == 8 + 3


def test_config_validation():
    for bad in ({"ranges": [{"start_hz": 1e6, "stop_hz": 2e6, "step_hz": 12500}]}, {"scan_mode": "x"}, {"hang_s": "a"},
                {"ranges": [{"start_hz": 144e6, "stop_hz": 146e6, "step_hz": 1}]}, {"stt": {"language": "español"}},
                {"channels": [{"freq_hz": 5e9}]}, {"wav_rate": 44100}):
        with pytest.raises(ch.ConfigError):
            ch.clean_config(bad)
    c = ch.clean_config({"open_db": 8, "close_db": 20})
    assert c["close_db"] == 8                                                                          # hysteresis never inverted
    assert ch.clean_config({"stt": {"language": "ES"}})["stt"]["language"] == "es"


def test_plan_windows_groups_and_avoids_dc():
    cs = chans([446006250 + 12500 * i for i in range(8)])
    ws = plan_windows(cs, FS)
    assert len(ws) == 1 and len(ws[0].channels) == 8
    assert all(abs(o) >= 5.9e3 for o in ws[0].offsets())                                              # DC spike between two measured bands
    wide = chans(range(144000000, 146000001, 12500))
    ws = plan_windows(wide, FS)
    assert len(ws) >= 3 and sum(len(w.channels) for w in ws) == len(wide)
    for w in ws:
        assert max(abs(o) for o in w.offsets()) < 0.4 * FS
        assert all(abs(o) >= 5.9e3 for o in w.offsets())


def test_gate_hysteresis_hang_and_end():
    g = Gate(0.0, close_db=6.0, hang_s=2.0, max_s=100.0)
    assert g.update(0.1, 20) == "open"
    assert g.update(0.2, 7) == "open"                      # between close and open threshold: still open
    assert g.update(0.3, 3) == "hang"
    assert g.update(2.0, 3) == "hang"                      # 1.8 s after the last open sample
    assert g.update(2.1, 12) == "open"                     # signal came back inside the hang time: same transmission
    assert g.update(3.0, 0) == "hang"
    assert g.update(4.2, 0) == "end" and g.reason == "signal lost"
    g = Gate(0.0, 6.0, 2.0, max_s=5.0)
    assert g.update(5.0, 30) == "end" and g.reason == "max duration"


def test_gate_treats_a_big_drop_as_signal_gone():
    # the wanted signal (28 dB) stops and an adjacent carrier (11 dB, above close_db) is left: that is not "open"
    g = Gate(0.0, close_db=6.0, hang_s=1.0, max_s=100.0, drop_db=12.0)
    t = 0.0
    for _ in range(10):
        t += 0.05
        assert g.update(t, 28) == "open"
    assert g.update(t + 0.05, 11) == "hang"
    assert g.update(t + 1.2, 11) == "end"
    off = Gate(0.0, 6.0, 1.0, 100.0, drop_db=0.0)
    off.update(0.1, 28)
    assert off.update(0.2, 11) == "open"                      # drop detection off: only close_db counts
    weak = Gate(0.0, 6.0, 1.0, 100.0, drop_db=12.0)           # a signal that never was strong is not affected
    for i in range(20):
        assert weak.update(i * 0.05, 11) == "open"


def test_hit_picks_strongest_and_respects_lockout_and_busy():
    cs = chans([446006250, 446018750, 446031250])
    lg = ScanLogic(cs, FS, open_db=9.0, lockout=[446018750])
    w = lg.windows[0]
    assert lg.pick_hit(w, [2, 3, 4], 0) is None
    c, snr = lg.pick_hit(w, [12, 30, 20], 0)
    assert c.freq_hz == 446031250 and snr == 20                       # the strongest (446018750) is locked out
    lg.set_busy(446031250, True)                                      # being followed by another receiver
    assert lg.pick_hit(w, [12, 30, 20], 0)[0].freq_hz == 446006250
    lg.set_busy(446031250, False)
    lg.unlock(446018750)
    assert lg.pick_hit(w, [12, 30, 20], 0)[0].freq_hz == 446018750


def test_priority_channel_wins_and_is_visited_periodically():
    cs = chans([446006250, 446018750]) + [ch.Channel(144800000, "nfm", 12500.0, priority=True)] + chans([433000000])
    lg = ScanLogic(cs, FS, priority_period_s=2.0)
    w = lg.windows[0]
    pri = [c for x in lg.windows for c in x.channels if c.priority][0]
    # a weaker priority channel beats a stronger normal one in the same window
    win = plan_windows([ch.Channel(145000000, "nfm", 12500.0), ch.Channel(145012500, "nfm", 12500.0, priority=True)], FS)[0]
    assert lg.pick_hit(win, [40, 15], 0)[0].priority
    seen = []
    for k in range(12):
        seen.append(lg.next_window(now=k * 0.5))
    pw = [s for s in seen if s.priority and len(s.channels) == 1 and s.channels[0] is pri or s in lg.pri_windows]
    assert len(pw) >= 2                                              # revisited every priority_period_s
    assert len({s.index for s in seen if s not in lg.pri_windows}) >= 2     # and the normal windows still advance


def test_priority_hit_while_listening_to_normal_channel():
    cs = chans([446006250]) + [ch.Channel(446031250, "nfm", 12500.0, priority=True)]
    lg = ScanLogic(cs, FS)
    w = lg.windows[0]
    assert lg.priority_hit(w, [30, 5], 0, cs[0]) is None
    h = lg.priority_hit(w, [5, 20], 0, cs[0])
    assert h and h[0].freq_hz == 446031250
    assert lg.priority_hit(w, [5, 20], 0, w.channels[1]) is None      # already on the priority channel


def test_temporary_lockout_expires():
    lg = ScanLogic(chans([446006250]), FS)
    lg.lock_temporarily(446006250, now=10.0, seconds=60.0)
    assert lg.is_locked(446006250 + 300, 20.0)                        # frequency tolerance
    assert lg.pick_hit(lg.windows[0], [30], 20.0) is None
    assert not lg.is_locked(446006250, 71.0)
    assert lg.pick_hit(lg.windows[0], [30], 71.0) is not None


def test_round_robin_covers_all_windows():
    lg = ScanLogic(chans(range(144000000, 145500001, 12500)), FS)
    n = len(lg.windows)
    idx = [lg.next_window(i).index for i in range(2 * n)]
    assert idx == list(range(n)) * 2 and lg.cycles == 2
