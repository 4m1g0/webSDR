import numpy as np
import pytest

from tetra_sdr.decoder import Event
from tetra_sdr.web.hub import Hub
from tetra_sdr.web.store import SAMPLE_RATE, ChannelBuffer

R = SAMPLE_RATE


def tone(seconds, value=1000):
    return np.full(int(round(seconds * R)), value, dtype=np.int16)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def drive(hub, lis, clock, seconds, step=0.1, feed=None):
    """Advance the fake clock, calling `feed(t)` (producer) and lis.poll each step. Returns list of chunks."""
    got = []
    for _ in range(int(round(seconds / step))):
        clock.t += step
        if feed:
            feed(clock.t)
        got += lis.poll(clock.t)
    return got


# --------------------------------------------------------------------------------- store

def test_read_skips_gaps():
    b = ChannelBuffer()
    b.publish("a", 100.0, tone(1.0, 1), final=True)
    b.publish("b", 105.0, tone(1.0, 2), final=True)
    pcm, cur = b.read(100.0, 10)
    assert len(pcm) == R and pcm[0] == 1 and cur == pytest.approx(101.0)
    pcm, cur = b.read(cur, 10)            # cursor in the gap -> jumps to the next segment
    assert len(pcm) == R and pcm[0] == 2 and cur == pytest.approx(106.0)
    assert b.read(cur, 10) == (None, cur)
    assert b.live_end() == pytest.approx(106.0)
    assert b.unheard(101.0) == pytest.approx(1.0)
    assert b.first_unheard_start(101.0) == pytest.approx(105.0)
    assert b.first_unheard_start(106.0) is None


def test_read_chunks_and_growing_segment():
    b = ChannelBuffer()
    b.publish("a", 10.0, tone(0.5, 7))
    pcm, cur = b.read(10.0, 0.1)
    assert len(pcm) == 800 and cur == pytest.approx(10.1)
    pcm, cur = b.read(10.1, 5)
    assert len(pcm) == 3200 and cur == pytest.approx(10.5)
    assert b.read(cur, 5) == (None, cur)  # non-final: wait for more
    b.publish("a", 10.0, tone(0.25, 8))    # later publish appends to the same segment
    pcm, cur2 = b.read(cur, 5)
    assert len(pcm) == 2000 and pcm[0] == 8 and cur2 == pytest.approx(10.75)
    b.publish("a", 10.0, None, final=True)
    assert b.timeline(0)[0]["final"] is True


def test_buffer_grows_past_initial_capacity():
    b = ChannelBuffer()
    for i in range(30):
        b.publish("long", 0.0, tone(5.0, i))
    pcm, _ = b.read(149.9, 1)
    assert pcm[0] == 29 and len(pcm) == 800


def test_undecodable_segment_in_timeline_but_not_read():
    b = ChannelBuffer()
    b.publish("a", 100.0, tone(1.0, 1), final=True)
    b.publish("enc", 102.0, None, ok=False, duration=3.0, final=True,
              call={"group": 5, "talker": 9, "encrypted": True})
    b.publish("c", 106.0, tone(1.0, 3), final=True)
    pcm, cur = b.read(101.0, 10)
    assert pcm[0] == 3 and cur == pytest.approx(107.0)   # skipped the undecodable one
    assert b.unheard(100.0) == pytest.approx(2.0)
    tl = b.timeline(0)
    enc = [s for s in tl if s["sid"] == "enc"][0]
    assert enc["ok"] is False and enc["end"] == pytest.approx(105.0) and enc["encrypted"] and enc["group"] == 5
    assert b.live_end() == pytest.approx(107.0)


def test_retention_pruning():
    b = ChannelBuffer(retention=60)
    b.publish("old", 100.0, tone(1.0), final=True)
    b.publish("new", 190.0, tone(1.0), final=True)
    b.prune(200.0)
    assert [s["sid"] for s in b.timeline(0)] == ["new"]
    b.prune(260.0)
    assert b.timeline(0) == []


def test_segments_kept_ordered_by_start():
    b = ChannelBuffer()
    b.publish("late", 20.0, tone(1.0, 2), final=True)
    b.publish("early", 10.0, tone(1.0, 1), final=True)
    assert [s["sid"] for s in b.timeline(0)] == ["early", "late"]
    assert b.read(0.0, 1)[0][0] == 1


# --------------------------------------------------------------------------------- listener

def make(clock=None):
    clock = clock or Clock()
    hub = Hub(carrier="400.000 MHz", retention=1800, clock=clock)
    return hub, clock


def total(chunks):
    return sum(len(p) for _, _, p in chunks) / R


def test_backlog_on_channel_switch_while_other_kept_recording():
    hub, clock = make()
    lis = hub.new_listener()                          # joins at t=1000

    def feed(t):                                      # both channels produce 1 s of audio per second
        for tn, val in ((1, 11), (2, 22)):
            hub.publish_audio(tn, f"s{tn}", 1000.0, tone(0.1, val))
    feed(clock.t)
    lis.select("TS1")
    got = drive(hub, lis, clock, 3.0, feed=feed)
    assert {c for c, _, _ in got} == {"TS1"} and all(p[0] == 11 for _, _, p in got)
    assert total(got) == pytest.approx(3.0, abs=0.5)
    gen = lis.gen
    lis.select("TS2")                                 # TS2 was recording the whole time -> backlog from join
    assert lis.gen > gen
    got = drive(hub, lis, clock, 0.5, feed=None)
    assert got and got[0][0] == "TS2" and got[0][1] == pytest.approx(1000.0) and got[0][2][0] == 22
    # paced: never more than elapsed + lead
    assert total(got) <= 0.5 + 0.4 + 0.11
    assert hub.snapshot(lis)["channels"][0]["unheard"] > 0   # TS1 has audio recorded after the cursor too


def test_live_jump_and_mark_heard():
    hub, clock = make()
    hub.publish_audio(1, "a", 1000.0, tone(10.0, 5), final=True)
    lis = hub.new_listener()
    lis.select("TS1", "live")
    assert lis.cursor("TS1") == pytest.approx(1010.0)
    assert drive(hub, lis, clock, 1.0) == []          # nothing newer than the live edge
    lis.select("TS1")                                 # backlog = cursor, which is already live
    lis2 = hub.new_listener()
    lis2.join = 1000.0
    assert hub.snapshot(lis2)["channels"][0]["unheard"] == pytest.approx(10.0)
    lis2.mark_heard("TS1")
    assert hub.snapshot(lis2)["channels"][0]["unheard"] == 0
    lis2.select("TS1", "backlog")
    lis2.seek("TS1", 1002.0)
    lis2.live()
    assert lis2.cursor("TS1") == pytest.approx(1010.0)


def test_rewind_back():
    hub, clock = make()
    hub.publish_audio(1, "a", 1000.0, np.arange(20 * R, dtype=np.int16) % 1000, final=True)
    lis = hub.new_listener()
    lis.join = 1000.0
    lis.select("TS1")
    got = drive(hub, lis, clock, 5.0)
    play_end = got[-1][1] + len(got[-1][2]) / R        # cursor after everything sent
    played = clock.t - 1000.0                          # nothing sent before clock started at 1000
    lis.back(3.0)
    # cursor = playhead (play_end minus not-yet-played lead) - 3 s
    expect = play_end - (play_end - 1000.0 - played if play_end - 1000.0 > played else 0.0) - 3.0
    assert lis.cursor("TS1") == pytest.approx(expect, abs=0.15)
    got = drive(hub, lis, clock, 0.2)
    assert got and got[0][1] == pytest.approx(expect, abs=0.15)


def test_auto_switch_after_silence():
    hub, clock = make()
    hub.publish_audio(1, "a", 1000.0, tone(2.0, 1), final=True)
    hub.publish_audio(2, "b", 1001.0, tone(2.0, 2), final=True)
    lis = hub.new_listener()
    lis.join = 1000.0
    lis.set_auto(True, 3.0)
    lis.select("TS1")
    got = drive(hub, lis, clock, 2.5)                 # TS1 plays its 2 s
    assert {c for c, _, _ in got} == {"TS1"} and lis.current == "TS1"
    got = drive(hub, lis, clock, 1.0)                 # silent < 3 s: stays
    assert lis.current == "TS1"
    got = drive(hub, lis, clock, 4.0)
    assert lis.current == "TS2"
    assert got and got[0][0] == "TS2" and got[0][2][0] == 2
    # no more unheard anywhere -> stays on TS2 and does not flap
    drive(hub, lis, clock, 8.0)
    assert lis.current == "TS2"


def test_auto_switch_picks_oldest_unheard_and_ignores_tiny_backlog():
    hub, clock = make()
    hub.publish_audio(1, "a", 1000.0, tone(1.0, 1), final=True)
    hub.publish_audio(2, "b", 1003.0, tone(0.2, 2), final=True)    # < 0.3 s: not worth switching
    hub.publish_audio(3, "c", 1005.0, tone(1.0, 3), final=True)
    hub.publish_audio(4, "d", 1002.0, tone(1.0, 4), final=True)
    lis = hub.new_listener()
    lis.join = 1000.0
    lis.set_auto(True, 2.0)
    lis.select("TS1")
    drive(hub, lis, clock, 6.0)
    assert lis.current == "TS4"                         # oldest unheard start


def test_pacing_and_underrun_reset():
    hub, clock = make()
    hub.publish_audio(1, "a", 1000.0, tone(60.0, 1), final=True)
    lis = hub.new_listener()
    lis.join = 1000.0
    lis.select("TS1")
    first = lis.poll(clock.t)                           # initial burst limited to the lead
    assert total(first) == pytest.approx(0.4, abs=0.11)
    assert lis.poll(clock.t) == []
    got = drive(hub, lis, clock, 10.0)
    assert total(got) == pytest.approx(10.0, abs=0.25)   # real-time pace, not faster
    clock.t += 5.0                                      # client stalled/starved: run restarts cleanly
    again = lis.poll(clock.t)
    assert total(again) == pytest.approx(0.4, abs=0.11)


def test_pause_keeps_cursor_and_rewinds_unplayed_lead():
    hub, clock = make()
    hub.publish_audio(1, "a", 1000.0, tone(30.0, 1), final=True)
    lis = hub.new_listener()
    lis.join = 1000.0
    lis.select("TS1")
    drive(hub, lis, clock, 2.0)
    gen = lis.gen
    lis.set_paused(True)
    assert lis.gen > gen
    c = lis.cursor("TS1")
    assert c == pytest.approx(1000.0 + 2.0, abs=0.11)     # playhead, not playhead + 0.4 s lead
    assert drive(hub, lis, clock, 1.0) == []
    assert lis.cursor("TS1") == c
    lis.set_paused(False)
    got = drive(hub, lis, clock, 0.2)
    assert got and got[0][1] == pytest.approx(c)


def test_switching_away_and_back_resumes_where_it_was_playing():
    hub, clock = make()
    hub.publish_audio(1, "a", 1000.0, tone(30.0, 1), final=True)
    hub.publish_audio(2, "b", 1000.0, tone(30.0, 2), final=True)
    lis = hub.new_listener()
    lis.join = 1000.0
    lis.select("TS1")
    drive(hub, lis, clock, 3.0)
    lis.select("TS2")
    drive(hub, lis, clock, 1.0)
    lis.select("TS1")
    got = drive(hub, lis, clock, 0.2)
    assert got[0][0] == "TS1" and got[0][1] == pytest.approx(1003.0, abs=0.11)


def test_stop_and_unknown_channel():
    hub, clock = make()
    lis = hub.new_listener()
    lis.select("TS3")                                  # unknown channel is created empty
    assert "TS3" in hub.channel_ids() and drive(hub, lis, clock, 1.0) == []
    lis.select(None)
    assert hub.snapshot(lis)["player"]["channel"] is None
    hub.remove_listener(lis)


# --------------------------------------------------------------------------------- hub

def ev(kind, text="", **data):
    return Event(kind, text, data, t=1000.0)


def test_call_table_labels_segments():
    hub, clock = make()
    hub.on_event(ev("call", "D-SETUP", cmce="D-SETUP", call_id=77, ssi=1193046, calling_party_ssi=48879,
                    encryption_flag=0, timeslot_assigned=4))
    hub.publish_audio(2, "s1", 1000.0, tone(1.0), final=False)
    lis = hub.new_listener()
    s = hub.snapshot(lis)
    ch = s["channels"][0]
    assert ch["id"] == "TS2" and ch["call"] == {"call_id": 77, "group": 1193046, "talker": 48879,
                                                "encrypted": False}
    assert ch["segments"][0]["group"] == 1193046 and ch["segments"][0]["talker"] == 48879
    hub.on_event(ev("call", "D-TX-GRANTED", cmce="D-TX-GRANTED", call_id=77, ssi=1193046,
                    transmitting_party_ssi=555))
    hub.publish_audio(2, "s1", 1000.0, tone(0.5))       # same segment, label refreshed
    s = hub.snapshot(lis)
    assert s["channels"][0]["segments"][0]["talker"] == 555 and s["calls"][0]["talker"] == 555
    assert s["calls"][0]["state"] == "active" and s["calls"][0]["tn"] == 2 and s["calls"][0]["caller"] == 48879
    # release: no label for the channel, but the segment keeps the one it had even if audio arrives late
    hub.on_event(ev("call", "D-RELEASE", cmce="D-RELEASE", call_id=77))
    hub.publish_audio(2, "s1", 1000.0, tone(0.2), final=True)
    s = hub.snapshot(lis)
    assert s["channels"][0]["call"] is None and s["calls"][0]["state"] == "ended"
    assert s["channels"][0]["segments"][0]["talker"] == 555
    # long after the release a new segment on that TN is not labelled with the dead call
    clock.t += 30
    hub.publish_audio(2, "s2", clock.t, tone(0.5))
    seg = [x for x in hub.snapshot(lis)["channels"][0]["segments"] if x["sid"] == "s2"][0]
    assert seg["talker"] is None and seg["group"] is None


def test_encrypted_flag_and_multiple_timeslots():
    hub, _ = make()
    hub.on_event(ev("call", "D-SETUP", cmce="D-SETUP", call_id=5, ssi=9, calling_party_ssi=1, encryption_flag=1,
                    timeslot_assigned=0b1010))
    hub.publish_audio(1, "a", 1000.0, tone(0.5))
    hub.publish_audio(3, "b", 1000.0, tone(0.5))
    s = hub.snapshot(hub.new_listener())
    assert [c["id"] for c in s["channels"]] == ["TS1", "TS3"]
    assert all(c["call"]["encrypted"] and c["call"]["call_id"] == 5 for c in s["channels"])


def test_feed_events_since_and_cap():
    hub, _ = make()
    hub.on_event(ev("sync", "TMO sync"))
    hub.on_event(ev("traffic", "ignored"))
    hub.on_event(ev("sds", "SDS hello"))
    msgs, idx = hub.events_since(0)
    assert [m["text"] for m in msgs] == ["TMO sync", "SDS hello"] and msgs[0]["type"] == "event" and idx == 2
    assert hub.events_since(idx) == ([], 2)
    for i in range(400):
        hub.on_event(ev("info", f"e{i}"))
    msgs, idx = hub.events_since(0)
    assert len(msgs) == 300 and msgs[-1]["text"] == "e399" and idx == 402
    msgs, _ = hub.events_since(idx - 2)
    assert [m["text"] for m in msgs] == ["e398", "e399"]


def test_snapshot_shape_and_active_flag():
    hub, clock = make()
    hub.set_net({"synced": True, "mode": "TMO", "mcc": 214, "source": "demo"})
    hub.publish_audio(1, "a", 1000.0, tone(1.0))
    lis = hub.new_listener()
    s = hub.snapshot(lis)
    assert set(s) == {"type", "now", "net", "channels", "player", "calls"} and s["type"] == "state"
    assert s["net"]["synced"] and s["net"]["mcc"] == 214 and s["net"]["carrier"] == "400.000 MHz"
    assert set(s["net"]) >= {"mode", "mnc", "cc", "la", "freq_hz", "encryption", "bursts_ok", "bursts_bad",
                             "traffic_slots", "freq_error_hz", "source", "carrier"}
    assert set(s["player"]) == {"channel", "cursor", "behind", "playing", "paused", "auto", "auto_silence"}
    ch = s["channels"][0]
    assert set(ch) == {"id", "label", "active", "call", "live_end", "unheard", "cursor", "segments"}
    assert ch["active"] is True
    clock.t += 5
    assert hub.snapshot(lis)["channels"][0]["active"] is False


def test_timeline_window_and_playing_flag():
    hub, clock = make()
    hub.publish_audio(1, "old", 1000.0, tone(1.0), final=True)
    hub.publish_audio(1, "recent", 1550.0, tone(1.0), final=True)
    clock.t = 1700.0                                   # 'old' ended 699 s ago: outside the 600 s window
    lis = hub.new_listener()
    s = hub.snapshot(lis)
    assert [x["sid"] for x in s["channels"][0]["segments"]] == ["recent"]
    lis.join = 1000.0
    lis.select("TS1")
    assert s["player"]["playing"] is False
    clock.t += 0.1
    lis.poll(clock.t)
    assert hub.snapshot(lis)["player"]["playing"] is True


def test_recent_calls_newest_first_and_call_id_reuse():
    hub, clock = make()
    lis = hub.new_listener()
    for cid in range(1, 41):                          # more calls than the UI shows
        hub._on_cmce({"cmce": "D-SETUP", "call_id": cid, "ssi": 100 + cid}, 1000.0 + cid)
        hub._on_cmce({"cmce": "D-RELEASE", "call_id": cid}, 1000.0 + cid)
    # the network reuses call id 3 for a brand new call
    hub._on_cmce({"cmce": "D-SETUP", "call_id": 3, "ssi": 999}, 1100.0)
    calls = hub.snapshot(lis)["calls"]
    assert calls[0]["call_id"] == 3 and calls[0]["state"] == "active" and calls[0]["group"] == 999
    assert calls[0]["t"] == 1100.0
    assert [c["t"] for c in calls] == sorted((c["t"] for c in calls), reverse=True)
    assert calls[1]["call_id"] == 40


def test_listener_starts_by_itself_with_auto_on_and_respects_stop():
    hub, clock = make()
    lis = hub.new_listener()
    assert lis.auto and lis.current is None
    assert lis.poll(clock.t) == []                    # nothing to play yet
    hub.publish_audio(2, "TS2", clock.t, tone(1.0, 5))
    clock.t += 0.5
    out = lis.poll(clock.t)
    assert out and lis.current == "TS2"                # picked the channel with unheard audio, no click needed
    from tetra_sdr.web.server import handle_command
    handle_command(lis, {"type": "stop"})
    hub.publish_audio(3, "TS3", clock.t, tone(1.0, 7))
    clock.t += 0.5
    assert lis.poll(clock.t) == [] and lis.current is None     # an explicit Stop is respected
    handle_command(lis, {"type": "select", "channel": "TS3", "from": "backlog"})
    assert lis.poll(clock.t) and lis.current == "TS3"
