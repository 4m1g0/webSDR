"""Scanner app end to end on synthetic receivers: websocket, REST API, pool behaviour (preemption, extra receivers)."""
import asyncio
import json
import struct
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.scanner.app import ScannerApp
from websdr.apps.scanner.stt import FakeTranscriber
from websdr.device import DeviceError, DeviceManager


def run(coro):
    return asyncio.run(coro)


class Fake:
    id = "fake"

    def __init__(self, mgr):
        self.mgr, self.deactivated = mgr, False

    async def deactivate(self):
        self.deactivated = True
        await self.mgr.release(self)


class Rig:
    def __init__(self, tmp_path, n=1, cfg=None):
        self.app = ScannerApp(None, base_dir=tmp_path, demo_speed=3.0,
                              transcriber_factory=lambda b, m, a: FakeTranscriber(script=["Unidad uno, aquí central: sin novedad, cambio"] * 50))
        self.app._load_config = lambda: None
        self.app.cfg = {**self.app.cfg}
        self.manager = DeviceManager.demo(n, lambda d: self.app.demo_install(d))
        self.app.manager = self.manager
        from websdr.apps.scanner import channels as chmod
        from websdr.apps.scanner.synth import DEMO_RANGES
        self.app.cfg = chmod.clean_config({"presets": {}, "ranges": DEMO_RANGES, "hang_s": 1.0, "stt": {"backend": "fake", "model": "fake"},
                                           "max_extra": 2, **(cfg or {})})
        self.app._cfg_loaded = True

    async def __aenter__(self):
        main = web.Application()
        main.add_subapp("/scanner/", self.app.subapp())
        self.client = TestClient(TestServer(main))
        await self.client.start_server()
        return self

    async def __aexit__(self, *a):
        await self.app.shutdown()
        await self.client.close()

    async def ws(self):
        return await self.client.ws_connect("/scanner/ws")

    async def wait_row(self, ws, n=1, seconds=45, kinds=("tx_end",)):
        got, bins = [], 0
        t0 = time.monotonic()
        while time.monotonic() - t0 < seconds:
            try:
                m = await ws.receive(timeout=1.0)
            except asyncio.TimeoutError:
                continue
            if m.type == web.WSMsgType.BINARY:
                bins += 1
            elif m.type == web.WSMsgType.TEXT:
                d = json.loads(m.data)
                if d["type"] in kinds:
                    got.append(d)
                    if len(got) >= n:
                        break
        return got, bins


def test_ws_feed_spectrum_log_audio_export_delete(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            ws = await r.ws()
            first = json.loads((await ws.receive(timeout=5)).data)
            assert first["type"] == "config" and first["config"]["ranges"] and first["presets"]
            ends, bins = await r.wait_row(ws, n=2)
            assert len(ends) == 2 and bins > 3                                # spectrum frames arrive
            row = ends[0]["row"]
            assert row["freq_hz"] and row["path"] and row["mode"] in ("nfm", "am")
            # the transcript arrives later as a "row" update
            upd, _ = await r.wait_row(ws, n=1, seconds=15, kinds=("row",))
            assert upd and upd[0]["row"]["stt_status"] in ("done", "no_speech")
            st = await (await r.client.get("/scanner/api/status")).json()
            assert st["running"] and st["engine"]["counters"]["tx"] >= 2 and st["stt"]["backend"] == "fake"
            # log API
            j = await (await r.client.get("/scanner/api/log?limit=10")).json()
            assert j["total"] >= 2 and j["rows"][0]["time"]
            one = await (await r.client.get(f"/scanner/api/log/{row['id']}")).json()
            assert one["id"] == row["id"]
            j2 = await (await r.client.get(f"/scanner/api/log?freq={row['freq_hz']}&tol=1000")).json()
            assert j2["total"] >= 1 and all(abs(x["freq_hz"] - row["freq_hz"]) <= 1000 for x in j2["rows"])
            assert (await (await r.client.get("/scanner/api/log?day_from=2001-01-01&day_to=2001-01-02")).json())["total"] == 0
            assert (await r.client.get("/scanner/api/log?limit=x")).status == 400
            # audio
            a = await r.client.get(f"/scanner/api/audio/{row['id']}.wav")
            body = await a.read()
            assert a.status == 200 and body[:4] == b"RIFF" and body[8:12] == b"WAVE" and struct.unpack_from("<H", body, 22)[0] == 1
            assert (await r.client.get("/scanner/api/audio/99999.wav")).status == 404
            assert (await r.client.get("/scanner/api/audio/abc.wav")).status in (400, 404)
            # export
            csv_ = await (await r.client.get("/scanner/api/export.csv")).text()
            assert csv_.splitlines()[0].startswith("time,freq_hz,mode") and str(row["freq_hz"]) in csv_
            js = await (await r.client.get("/scanner/api/export.json?source=scan")).json()
            assert len(js) >= 2
            # delete: refuses an empty filter, then by id and by filter
            assert (await r.client.post("/scanner/api/log/delete", json={"filter": {}})).status == 400
            assert (await r.client.post("/scanner/api/log/delete", json={})).status == 400
            d = await (await r.client.delete(f"/scanner/api/log/{row['id']}")).json()
            assert d["deleted"] == 1 and (await r.client.get(f"/scanner/api/audio/{row['id']}.wav")).status == 404
            assert (await r.client.delete("/scanner/api/log/999999")).status == 404
            d = await (await r.client.post("/scanner/api/log/delete", json={"filter": {"source": "scan"}})).json()
            assert d["deleted"] >= 1
            await ws.close()
    run(go())


def test_config_roundtrip_validation_lockout_and_restart(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            ws = await r.ws()
            await ws.receive(timeout=5)
            c = await (await r.client.get("/scanner/api/config")).json()
            assert c["config"]["scan_mode"] == "list" and c["presets"][0]["id"] == "pmr446"
            bad = await r.client.post("/scanner/api/config", json={"ranges": [{"start_hz": 5, "stop_hz": 6, "step_hz": 12500}]})
            assert bad.status == 400 and "error" in await bad.json()
            assert (await r.client.post("/scanner/api/config", json={"hang_s": "x"})).status == 400
            ok = await (await r.client.post("/scanner/api/config", json={"hang_s": 3.5, "lockout": [446006250],
                                                                           "stt": {"language": "es", "model": "tiny"}})).json()
            assert ok["config"]["hang_s"] == 3.5 and ok["config"]["stt"]["language"] == "es" and ok["config"]["stt"]["model"] == "tiny"
            assert (tmp_path / "settings.json").exists()
            await ws.send_str(json.dumps({"type": "lockout", "freq_hz": 446031250, "on": True}))
            await asyncio.sleep(0.5)
            assert sorted((await (await r.client.get("/scanner/api/config")).json())["config"]["lockout"]) == [446006250, 446031250]
            await ws.send_str(json.dumps({"type": "lockout", "freq_hz": 446006250, "on": False}))
            await asyncio.sleep(0.5)
            assert (await (await r.client.get("/scanner/api/config")).json())["config"]["lockout"] == [446031250]
            await ws.send_str(json.dumps({"type": "nonsense"}))
            m = None
            for _ in range(20):
                m = await ws.receive(timeout=3)
                if m.type == web.WSMsgType.TEXT and json.loads(m.data)["type"] == "error":
                    break
            assert json.loads(m.data)["type"] == "error"
            # stop / start through the API; a stopped scanner does not restart by itself when a browser reconnects
            st = await (await r.client.post("/scanner/api/stop")).json()
            assert st["running"] is False and r.manager.holds(r.app) == []
            ws2 = await r.ws()
            await asyncio.sleep(0.8)
            assert r.app.status()["running"] is False
            st = await (await r.client.post("/scanner/api/start")).json()
            assert st["running"] is True
            await ws.close()
            await ws2.close()
    run(go())


def test_pool_preemption_and_extra_receivers(tmp_path):
    async def go():
        async with Rig(tmp_path, n=3) as r:
            await r.app.activate()
            await asyncio.sleep(0.2)
            await r.app._grow()
            assert len(r.app.units) == 3 and len(r.manager.holds(r.app)) == 3       # 1 scanning + 2 followers (max_extra)
            assert [u.primary for u in r.app.units] == [True, False, False]
            # other apps need receivers: the pool takes the followers first (elastic leases), the scan carries on
            a, b, c = Fake(r.manager), Fake(r.manager), Fake(r.manager)
            await r.manager.acquire(a)
            await asyncio.sleep(0.3)
            assert r.app.status()["running"] and len(r.app.units) == 2 and len(r.manager.holds(r.app)) == 2
            await r.manager.acquire(b)
            await asyncio.sleep(0.3)
            assert r.app.status()["running"] and [u.primary for u in r.app.units] == [True]
            assert r.manager.holds(a) and r.manager.holds(b)
            # nothing elastic left: the third app preempts the scanner, which stops cleanly (idempotently)
            await r.manager.acquire(c)
            assert r.app.status()["running"] is False and r.manager.holds(r.app) == [] and r.app.units == []
            await r.app.deactivate()
            await r.app.deactivate()
            await r.manager.release(c)
            await r.app.activate()                                                 # and it can start again
            assert r.app.status()["running"]
    run(go())


def test_open_fails_cleanly_when_receiver_is_taken(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            orig = r.manager.new_device

            def taken(slot=None):
                d = orig(slot)
                d.revoked = True                                                  # as if another app took the lease while opening
                return d
            r.manager.new_device = taken
            with pytest.raises(DeviceError, match="taken by another"):
                await r.app.activate()
            assert r.manager.holds(r.app) == [] and not r.app.status()["running"]
            r.manager.new_device = orig
            await r.app.activate()
            assert r.app.status()["running"]
    run(go())


def test_factory_instance_and_lazy_files(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBSDR_SCANNER_DIR", str(tmp_path / "home"))
    app = ScannerApp(None, demo=False)
    assert not (tmp_path / "home").exists()                                       # nothing is created until it is used
    with pytest.raises(NotImplementedError):
        app.make_instance(2)
    assert app.id == "scanner" and app.title == "Scanner" and app.icon == "🎙️"


def test_ui_files_config_payload_band_filter_and_skip_command(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            html = await (await r.client.get("/scanner/")).text()
            assert "<title>Scanner" in html and "PMR Scanner" not in html and 'id="bands"' in html and 'id="btnRun"' in html
            assert 'id="advanced"' in html and 'id="entries"' in html                      # settings = custom entries + advanced block
            js = await (await r.client.get("/scanner/static/scanner.js")).text()
            assert "toggleBand" in js and "type: 'skip'" in js
            cfg = await (await r.client.get("/scanner/api/config")).json()
            by = {p["id"]: p for p in cfg["presets"]}
            assert by["marine"]["short"] == "Marine VHF" and by["pmr446"]["cycle_s"] > 0 and cfg["estimate"]["channels"] > 0
            # one click on a band = one config post; it is live at once and sent to every client
            ws = await r.ws()
            await ws.receive(timeout=5)
            j = await (await r.client.post("/scanner/api/config", json={"presets": {"pmr446": True, "marine": True}})).json()
            assert j["config"]["presets"] == {"pmr446": True, "marine": True} and j["estimate"]["channels"] >= 16 + 90
            msg = None
            for _ in range(40):
                m = json.loads((await ws.receive(timeout=5)).data)
                if m["type"] == "config":
                    msg = m
                    break
            assert msg and msg["config"]["presets"] == {"pmr446": True, "marine": True}
            ends, _ = await r.wait_row(ws, n=1)
            assert ends
            await ws.send_str(json.dumps({"type": "skip"}))                                # accepted even with nothing to skip
            await ws.send_str(json.dumps({"type": "pause"}))
            await ws.send_str(json.dumps({"type": "resume"}))
            band = ends[0]["row"]["extra"]["band"]
            lst = await (await r.client.get(f"/scanner/api/log?band={band}")).json()
            assert lst["total"] >= 1 and band in {b["value"] for b in lst["bands"]}
            none = await (await r.client.get("/scanner/api/log?band=nope")).json()
            assert none["total"] == 0
            bad = await ws.receive(timeout=3)
            assert bad.type != 8                                                           # no error closes the socket
    asyncio.run(go())
