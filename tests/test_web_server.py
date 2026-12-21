import asyncio
import io
import json
import struct
import time
import wave

import numpy as np
import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from tetra_sdr.decoder import Event
from tetra_sdr.web import live, server
from tetra_sdr.web.hub import Hub


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 20))


async def _client(hub, token=None):
    c = TestClient(TestServer(server.create_app(hub, token)))
    await c.start_server()
    return c


def parse_audio(data: bytes):
    typ, gen, cursor, idlen = struct.unpack_from("<BIdB", data, 0)
    ch = data[14:14 + idlen].decode()
    pcm = np.frombuffer(data[14 + idlen:], dtype="<i2")
    return typ, gen, cursor, ch, pcm


async def _recv_until(ws, pred, timeout=5.0):
    end = time.monotonic() + timeout
    seen = []
    while time.monotonic() < end:
        msg = await asyncio.wait_for(ws.receive(), end - time.monotonic())
        if msg.type == WSMsgType.BINARY:
            item = ("bin", parse_audio(msg.data))
        elif msg.type == WSMsgType.TEXT:
            item = ("json", json.loads(msg.data))
        else:
            raise AssertionError(f"ws closed: {msg.type}")
        seen.append(item)
        if pred(item):
            return item, seen
    raise AssertionError(f"timeout; saw {[(k, v.get('type') if k == 'json' else 'audio') for k, v in seen][:20]}")


def test_ws_state_select_audio_and_seek_flush():
    async def go():
        hub = Hub(carrier="test")
        c = await _client(hub)
        ws = await c.ws_connect("/ws")
        (_, st), _ = await _recv_until(ws, lambda i: i[0] == "json" and i[1]["type"] == "state")
        assert st["player"]["channel"] is None and st["channels"] == []
        start = hub.wall() + 0.1
        pcm = (np.sin(np.arange(24000) * 0.3) * 5000).astype(np.int16)        # 3 s
        hub.publish_audio(2, "s1", start, pcm, ok=True, final=True)
        await ws.send_json({"type": "select", "channel": "TS2", "from": "backlog"})
        (_, a), seen = await _recv_until(ws, lambda i: i[0] == "bin")
        typ, gen, cursor, ch, p = a
        assert typ == 1 and ch == "TS2" and gen >= 1 and abs(cursor - start) < 0.2 and len(p) == 800
        assert any(k == "json" and v["type"] == "flush" for k, v in seen)      # flush precedes the new generation
        await ws.send_json({"type": "seek", "channel": "TS2", "t": start + 2.0})
        (_, f), _ = await _recv_until(ws, lambda i: i[0] == "json" and i[1]["type"] == "flush" and i[1]["gen"] > gen)
        (_, a2), _ = await _recv_until(ws, lambda i: i[0] == "bin" and i[1][1] == f["gen"])
        assert abs(a2[2] - (start + 2.0)) < 0.3
        # state reflects the player and channel
        (_, st), _ = await _recv_until(ws, lambda i: i[0] == "json" and i[1]["type"] == "state"
                                       and i[1]["player"]["channel"] == "TS2")
        assert st["channels"][0]["id"] == "TS2" and st["channels"][0]["segments"]
        await ws.send_json({"type": "bogus"})
        (_, err), _ = await _recv_until(ws, lambda i: i[0] == "json" and i[1]["type"] == "error")
        await ws.close()
        await c.close()
        assert hub._listeners == set() or len(hub._listeners) == 0
    run(go())


def test_events_are_pushed():
    async def go():
        hub = Hub()
        c = await _client(hub)
        ws = await c.ws_connect("/ws")
        hub.on_event(Event("sds", 'SDS 1 -> 2 "hola"', {"cmce": "D-SDS-DATA", "sds_text": "hola"}))
        (_, ev), _ = await _recv_until(ws, lambda i: i[0] == "json" and i[1]["type"] == "event")
        assert ev["kind"] == "sds" and "hola" in ev["text"]
        await ws.close()
        await c.close()
    run(go())


def test_token_auth_query_and_cookie():
    async def go():
        hub = Hub()
        c = await _client(hub, token="s3cret")
        assert (await c.get("/api/state")).status == 401
        assert (await c.get("/api/state?token=wrong")).status == 401
        with pytest.raises(Exception):
            await c.ws_connect("/ws")
        r = await c.get("/?token=s3cret")
        assert r.status in (200, 503) and "tetra_token" in r.cookies          # 503 only if UI files are absent
        assert (await c.get("/api/state")).status == 200                       # cookie now carries the auth
        ws = await c.ws_connect("/ws")
        await ws.close()
        await c.close()
    run(go())


def test_api_state_and_wav():
    async def go():
        hub = Hub()
        t0 = hub.wall() - 10
        hub.publish_audio(3, "x", t0, np.full(8000, 1000, dtype=np.int16), ok=True, final=True)
        c = await _client(hub)
        r = await c.get("/api/state")
        assert (await r.json())["channels"][0]["id"] == "TS3"
        r = await c.get(f"/api/wav?channel=TS3&start={t0}&end={t0 + 1}")
        assert r.status == 200 and r.content_type == "audio/wav"
        with wave.open(io.BytesIO(await r.read())) as w:
            assert w.getframerate() == 8000 and w.getnframes() == 8000
        assert (await c.get("/api/wav?channel=TS9&start=0&end=1")).status == 404
        assert (await c.get("/api/wav")).status == 400
        await c.close()
    run(go())


def test_non_loopback_host_gets_a_token():
    assert server.prepare_binding("127.0.0.1", None) is None
    tok = server.prepare_binding("0.0.0.0", None)
    assert tok and len(tok) >= 12
    assert server.prepare_binding("0.0.0.0", "mine") == "mine"


# ---------------------------------------------------------------------------------------- LiveVoice

class FakeSpeech:
    def __init__(self, bad=0.0):
        self.bad, self.calls = bad, 0

    def decode(self, frames):
        self.calls += 1
        n = len(frames) * 480
        return (np.arange(n) % 30000).astype(np.int16), self.bad


class FakeHub:
    def __init__(self):
        self.pub, self.events = [], []

    def publish_audio(self, tn, sid, start, pcm, **kw):
        self.pub.append((tn, sid, start, pcm, kw))

    def on_event(self, ev):
        self.events.append(ev)


def _feed(lv, key, n, t0=0.0, step=0.0567):
    for i in range(n):
        lv.frame(key, np.zeros(432, dtype=np.uint8), t0 + i * step)


def test_livevoice_publishes_incrementally_without_duplicates():
    hub = FakeHub()
    lv = live.LiveVoice(hub, FakeSpeech(), t0=1000.0)
    for k in range(3):        # let the worker run between bursts of frames, like real-time arrival
        _feed(lv, (2, 5), 12, t0=k * 0.7)
        lv._jobs.join()
    lv.tick(100.0)            # gap -> close
    lv.finish()
    pubs = [p for p in hub.pub if p[0] == 2]
    assert len(pubs) >= 2                                   # partial publishes before the end
    assert pubs[-1][4]["final"] and not any(p[4]["final"] for p in pubs[:-1])
    assert len({p[1] for p in pubs}) == 1 and pubs[0][2] == 1000.0
    whole = np.concatenate([p[3] for p in pubs])
    assert len(whole) == 36 * 480
    assert (whole == (np.arange(len(whole)) % 30000).astype(np.int16)).all()   # no gaps or repeats


def test_livevoice_bad_frames_become_undecodable_segment():
    hub = FakeHub()
    lv = live.LiveVoice(hub, FakeSpeech(bad=0.9), t0=0.0)
    _feed(lv, (3, 9), 20)
    lv.tick(50.0)
    lv.finish()
    assert hub.pub and all(p[3] is None and p[4]["ok"] is False for p in hub.pub)
    assert hub.pub[-1][4]["final"] and abs(hub.pub[-1][4]["duration"] - 20 * 0.06) < 1e-6


def test_livevoice_ignores_blips_and_splits_long_spurts():
    hub = FakeHub()
    lv = live.LiveVoice(hub, FakeSpeech(), t0=0.0)
    _feed(lv, (1, 1), 2)
    lv.tick(10.0)
    lv.finish()
    assert hub.pub == []
    _feed(lv, (4, 1), 450, t0=20.0, step=0.06)               # 27 s of speech
    lv.finish()
    sids = {p[1] for p in hub.pub}
    assert len(sids) == 2
    total = sum(len(p[3]) for p in hub.pub)
    assert total == 450 * 480


def test_livevoice_survives_decoder_failure():
    class Boom:
        def decode(self, frames):
            raise RuntimeError("codec died")

    hub = FakeHub()
    lv = live.LiveVoice(hub, Boom(), t0=0.0)
    _feed(lv, (2, 1), 12)
    lv.finish()
    assert any("voice decoding failed" in e.text for e in hub.events)


# ---------------------------------------------------------------------------------------- demo

def test_demo_source_feeds_overlapping_calls():
    hub = Hub()
    demo = server.DemoSource(hub, speed=25.0)
    demo.start()
    time.sleep(1.6)                                           # ~40 s of scenario
    demo.stop()
    demo.join(timeout=3)
    assert {"TS2", "TS3"} <= set(hub.channel_ids())
    l = hub.new_listener()
    snap = hub.snapshot(l)
    assert snap["net"]["source"] == "demo" and snap["calls"]
    evs, _ = hub.events_since(0)
    assert any(e["kind"] == "call" and "D-SETUP" in e["text"] for e in evs)
    assert any(e["kind"] == "sds" for e in evs)
    segs = {c["id"]: c["segments"] for c in snap["channels"]}
    assert segs["TS2"] and segs["TS3"] and any(not s["ok"] for s in segs["TS2"] + segs["TS3"])
    assert any(s["talker"] for s in segs["TS2"])              # call labels reach the timeline


def test_synth_speech_is_audible_and_deterministic():
    a = server.synth_speech(2.0, 140.0, seed=1)
    b = server.synth_speech(2.0, 140.0, seed=1)
    assert (a == b).all() and len(a) == 16000 and np.abs(a).max() > 3000
