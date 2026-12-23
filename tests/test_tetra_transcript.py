"""TETRA tab transcript log: reads finished call segments from the TETRA hub (read-only), logs them in the shared store and
transcribes them with the shared Whisper service (fake transcriber here)."""
import json
import time
import types

import numpy as np

from websdr.apps.scanner.store import LogStore, read_wav
from websdr.apps.scanner.stt import FakeTranscriber, SttService
from websdr.apps.tetra.transcript import TetraTranscript, carrier_hz
from tetra_sdr.web.hub import Hub


def setup(tmp_path, enabled=True):
    clock = [1_000_000.0]
    hub = Hub(carrier="425.125 MHz", retention=600, clock=lambda: clock[0])
    store = LogStore(tmp_path)
    tr = FakeTranscriber(script=["Unidad uno a central, sin novedad"])
    cfg = {"stt": {"enabled": True, "backend": "fake", "model": "x", "language": "es", "queue": 8, "allow_download": False}}
    svc = SttService(store, lambda: cfg, factory=lambda b, m, a: tr)
    hook = TetraTranscript(hub, lambda: store, lambda: svc, settle_s=3.0, min_s=1.0)
    hook._enabled = enabled
    hook._since = clock[0] - 100
    return clock, hub, store, svc, hook, tr


def call(hub, cid, group, talker, tn_mask, enc=False, t=0.0):
    ev = types.SimpleNamespace(kind="call", t=t, text="", data={"cmce": "D-SETUP", "call_id": cid, "ssi": group, "calling_party_ssi": talker,
                                                                 "timeslot_assigned": tn_mask, "encryption_flag": enc})
    hub.on_event(ev)


def voice(seconds, rate=8000):
    t = np.arange(int(seconds * rate)) / rate
    return (np.sin(2 * np.pi * 150 * t) * np.clip(np.sin(2 * np.pi * 4 * t), 0, 1) * 9000).astype(np.int16)


def test_finished_call_is_logged_and_transcribed(tmp_path):
    clock, hub, store, svc, hook, tr = setup(tmp_path)
    call(hub, 7, group=2001, talker=1234567, tn_mask=8, t=clock[0])                 # timeslot 1
    pcm = voice(3.0)
    for i in range(0, len(pcm), 800):
        hub.publish_audio(1, "s1", clock[0] + i / 8000, pcm[i:i + 800])
    clock[0] += 3.0
    assert hook.poll(now=clock[0] + 1.0) == 0                                        # still "live": not finished yet
    assert store.query()[1] == 0
    assert hook.poll(now=clock[0] + 3.5) == 1                                        # 3.5 s after the last audio
    assert hook.poll(now=clock[0] + 9.0) == 0                                        # and never twice
    row = store.query()[0][0]
    assert row["source"] == "tetra" and row["mode"] == "tetra" and row["freq_hz"] == 425125000
    assert row["extra"]["group"] == 2001 and row["extra"]["talker"] == 1234567 and row["extra"]["channel"] == "TS1"
    assert "GSSI 2001" in row["label"] and "ISSI 1234567" in row["label"]
    assert abs(row["duration_s"] - 3.0) < 0.2 and row["rate"] == 8000
    x, rate = read_wav(store.abs(row["path"]))
    assert rate == 8000 and abs(len(x) - 24000) < 1600
    svc.start()
    assert svc.wait_idle(10)
    svc.stop()
    r = store.get(row["id"])
    assert r["stt_status"] == "done" and r["text"] == "Unidad uno a central, sin novedad" and r["language"] == "es"
    assert tr.calls == 1


def test_encrypted_short_and_disabled(tmp_path):
    clock, hub, store, svc, hook, tr = setup(tmp_path)
    call(hub, 8, group=3000, talker=42, tn_mask=4, enc=True, t=clock[0])             # timeslot 2, encrypted
    hub.publish_audio(2, "e1", clock[0], voice(2.0), final=True)
    hub.publish_audio(3, "short", clock[0], voice(0.4), final=True)                  # too short to be speech
    clock[0] += 5
    assert hook.poll(now=clock[0]) == 1
    rows = store.query()[0]
    assert len(rows) == 1 and rows[0]["path"] == "" and rows[0]["stt_status"] == "disabled" and "encrypted" in rows[0]["stt_reason"]
    assert svc.pending() == 0 and tr.calls == 0
    clock2, hub2, store2, svc2, hook2, _ = setup(tmp_path / "off", enabled=False)
    hub2.publish_audio(1, "a", clock2[0], voice(2.0), final=True)
    assert hook2.is_enabled() is False                                                  # the polling thread skips disabled hooks


def test_hook_does_not_touch_the_hub(tmp_path):
    clock, hub, store, svc, hook, tr = setup(tmp_path)
    hub.publish_audio(1, "a", clock[0], voice(2.0), final=True)
    before = (hub.channel_ids(), hub.buffer("TS1").timeline(0))
    hook.poll(now=clock[0] + 10)
    assert (hub.channel_ids(), hub.buffer("TS1").timeline(0)) == before
    assert carrier_hz(types.SimpleNamespace(carrier="demo")) == 0


# ------------------------------------------------------------------------------------------------- API and sharing
import asyncio

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.scanner.app import ScannerApp
from websdr.apps.tetra.app import TetraApp


def rig_apps(tmp_path):
    tr = FakeTranscriber(script=["Unidad uno a central, sin novedad", "Recibido, cambio y corto"])
    sc = ScannerApp(None, base_dir=tmp_path, transcriber_factory=lambda b, m, a: tr)
    sc._load_config = lambda: None
    sc.cfg["stt"] = {**sc.cfg["stt"], "backend": "fake", "model": "x", "allow_download": False, "language": "es"}
    tetra = TetraApp(None, demo=True)
    sc.attach_tetra(tetra)
    return sc, tetra, tr


def finished_call(tetra, gid, group, talker, tn, enc=False, seconds=2.5):
    hub = tetra.hub
    t0 = hub.wall() - 10
    call(hub, gid, group=group, talker=talker, tn_mask=1 << (4 - tn), enc=enc, t=t0)
    hub.publish_audio(tn, f"s{gid}", t0, voice(seconds), final=True)


def test_one_shared_service_one_store_and_single_transcription(tmp_path):
    sc, tetra, tr = rig_apps(tmp_path)
    tt = tetra.transcript
    assert tt.available and tt.get_store() is sc.store and tt.get_stt() is sc._ensure_stt()
    tt._since = tetra.hub.wall() - 100
    finished_call(tetra, 1, 2001, 111, 1)
    finished_call(tetra, 2, 2002, 222, 2, enc=True)
    assert tt.poll() == 2 and tt.poll() == 0
    stt = sc._ensure_stt()
    assert stt.wait_idle(10)
    rows = {r["extra"]["group"]: r for r in sc.store.query({"source": "tetra"})[0]}
    assert rows[2001]["stt_status"] == "done" and rows[2001]["text"].startswith("Unidad uno")
    assert rows[2002]["stt_status"] == "disabled" and rows[2002]["path"] == ""
    assert tr.calls == 1                                                             # the scanner did not transcribe it again
    assert sc.store.query({"source": "tetra", "group": 2001})[1] == 1 and sc.store.query({"source": "tetra", "channel": "TS2"})[1] == 1
    assert sc.store.query({"source": "scan"})[1] == 0                                # the scanner's own log view is unchanged
    assert {g["value"] for g in sc.store.distinct_extra("group", {"source": "tetra"})} == {2001, 2002}
    tt.stop()
    asyncio.run(sc.shutdown())


def test_transcript_http_panel_api(tmp_path):
    async def go():
        sc, tetra, tr = rig_apps(tmp_path)
        main = web.Application()
        main.add_subapp("/tetra/", tetra.subapp())
        async with TestClient(TestServer(main)) as c:
            tt = tetra.transcript
            tt._since = tetra.hub.wall() - 100
            finished_call(tetra, 1, 2001, 111, 1)
            finished_call(tetra, 2, 3003, 222, 2, seconds=2.0)
            tt.poll()
            await asyncio.get_running_loop().run_in_executor(None, lambda: sc._ensure_stt().wait_idle(10))
            j = await (await c.get("/tetra/api/transcript")).json()
            assert j["total"] == 2 and {g["value"] for g in j["groups"]} == {2001, 3003} and j["state"]["enabled"] is True
            assert (await (await c.get("/tetra/api/transcript?group=3003")).json())["total"] == 1
            assert (await (await c.get("/tetra/api/transcript?q=RECIBIDO")).json())["total"] == 1       # text search ignores case
            rid = next(r["id"] for r in j["rows"] if r["extra"]["group"] == 2001)
            wav = await c.get(f"/tetra/api/transcript/audio/{rid}.wav")
            assert wav.status == 200 and (await wav.read())[:4] == b"RIFF"
            assert (await c.get("/tetra/api/transcript/audio/99999.wav")).status == 404
            csv_txt = await (await c.get("/tetra/api/transcript/export.csv")).text()
            assert csv_txt.splitlines()[0].startswith("time,channel,group,talker") and "2001" in csv_txt and "Unidad uno" in csv_txt
            assert len(json.loads(await (await c.get("/tetra/api/transcript/export.json?group=2001")).text())) == 1
            st = await (await c.post("/tetra/api/transcript/enable", json={"enabled": False})).json()
            assert st["enabled"] is False and st["state"] == "disabled"
            assert json.loads((tmp_path / "tetra.json").read_text()) == {"enabled": False}      # remembered
            tt2 = TetraTranscript(tetra.hub, lambda: sc.store, lambda: sc._ensure_stt())
            assert tt2.is_enabled() is False
            ws = await c.ws_connect("/tetra/api/transcript/ws")
            assert (await ws.receive_json())["type"] == "state"
            await c.post("/tetra/api/transcript/enable", json={"enabled": True})
            assert (await asyncio.wait_for(ws.receive_json(), 3))["enabled"] is True
            tt.stop()
        await sc.shutdown()
    asyncio.run(go())


def test_panel_reports_unavailable_without_the_shared_service():
    async def go():
        tetra = TetraApp(None, demo=True)
        main = web.Application()
        main.add_subapp("/tetra/", tetra.subapp())
        async with TestClient(TestServer(main)) as c:
            r = await c.get("/tetra/api/transcript")
            assert r.status == 503
            assert tetra.transcript.state()["state"] == "unavailable"
    asyncio.run(go())


def test_demo_tetra_source_produces_rows_through_the_fake_transcriber(tmp_path):
    from tetra_sdr.web import server as tserver
    sc, tetra, tr = rig_apps(tmp_path)
    src = tserver.DemoSource(tetra.hub, speed=20.0)
    tetra.hub.carrier = "demo"
    tt = tetra.transcript
    tt._since = tetra.hub.wall() - 5
    tt.settle_s, tt.min_s = 1.0, 0.5
    src.start()
    try:
        for _ in range(100):
            tt.poll()
            if sc.store.query({"source": "tetra"})[1] >= 1:
                break
            time.sleep(0.3)
    finally:
        src.stop()
        src.join(timeout=5)
    assert sc.store.query({"source": "tetra"})[1] >= 1
    assert sc._ensure_stt().wait_idle(10)
    assert any(r["stt_status"] == "done" for r in sc.store.query({"source": "tetra"})[0])
    asyncio.run(sc.shutdown())
