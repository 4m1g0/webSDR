"""Satellite app end to end in demo mode (synthetic pass, scheduler, retunes, gallery) and its HTTP/WS API."""
import asyncio
import json
import time

import aiohttp
import numpy as np
import pytest
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.sat import app as sat_app
from websdr.apps.sat import orbit as ob
from websdr.apps.sat import png, synth
from websdr.apps.sat.gallery import Gallery
from websdr.apps.sat.tle import TleStore
from websdr.device import DeviceManager
from websdr.server import create_shell

ISS = ("ISS (ZARYA)\n1 25544U 98067A   08264.51782528 -.00002182  00000-0 -11606-4 0  2927\n"
       "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537\n")
ISS_EPOCH = ob.parse_tle_text(ISS)[0].epoch


def run(coro, timeout):
    return asyncio.run(asyncio.wait_for(coro, timeout))


def offline(url, timeout):
    raise OSError("offline")


class FixedClock:
    speed = 1.0

    def __init__(self, t):
        self.t = t

    def now(self):
        return self.t


def make(tmp_path, demo=True, clock=None, speed=30.0):
    apps = []

    def install(dev):
        dev.retune_latency_samples = 131072
        for a in apps:
            a.demo_install(dev)

    mgr = DeviceManager.demo(1, install)
    app = sat_app.SatApp(mgr, demo=demo, store=TleStore(tmp_path / "tle", offline), gallery=Gallery(tmp_path / "gal"),
                         clock=clock, demo_speed=speed)
    apps.append(app)
    return mgr, app, create_shell(apps, mgr, None)


async def next_json(ws, kinds, timeout=60.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            m = await ws.receive(timeout=2.0)
        except asyncio.TimeoutError:
            continue
        if m.type == aiohttp.WSMsgType.TEXT:
            d = json.loads(m.data)
            if d["type"] in kinds:
                return d
        elif m.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
            break
    raise AssertionError(f"no {kinds} within {timeout} s")


async def co_ui_page_and_catalogue(tmp_path):
    mgr, app, shell = make(tmp_path, demo=False)
    async with TestClient(TestServer(shell)) as cl:
        r = await cl.get("/sat/")
        assert r.status == 200 and "Satellites" in await r.text()
        r = await cl.get("/sat/static/sat.js")
        assert r.status == 200
        apps = await (await cl.get("/api/apps")).json()
        sat = next(a for a in apps if a["id"] == "sat")
        assert sat["title"] == "Satellites" and sat["icon"] == "🛰️" and not sat["can_instance"]
        st = await (await cl.get("/sat/api/state")).json()
        by = {s["catnr"]: s for s in st["sats"]}
        assert set(by) == {57166, 59051, 25544, 33591, 28654, 25338}
        for n in (33591, 28654, 25338):                    # NOAA-15/18/19: listed but flagged and off by default
            assert by[n]["enabled"] is False and by[n]["decoder"] == "apt" and "decommissioned" in by[n]["status_text"]
        assert by[57166]["decoder"] == "lrpt" and by[25544]["freq_hz"] == 145.8e6 and by[25544]["decoder"] == "sstv"
        assert st["decoders"]["sstv"] and st["decoders"]["apt"] and "lrpt" in st["decoders"]
        assert "Robot36" in st["modes"] and "PD180" in st["modes"] and st["observer"] is None
        assert (await cl.get("/api/devices")).status == 200
        assert not mgr.holds(app)                           # idle: no receiver is held


async def co_config_validation_and_passes_from_pasted_tle(tmp_path):
    mgr, app, shell = make(tmp_path, demo=False, clock=FixedClock(ISS_EPOCH + 3600))
    async with TestClient(TestServer(shell)) as cl:
        for bad in ({"observer": {"lat": 91, "lon": 0}}, {"observer": {"lat": "x", "lon": 0}}, {"sats": {"25544": {"freq_hz": 5}}},
                    {"sats": {"25544": {"decoder": "nope"}}}):
            r = await cl.post("/sat/api/config", json=bad)
            assert r.status == 400, bad
        assert (await (await cl.get("/sat/api/passes")).json())["passes"] == []        # no position: no passes, no default
        r = await cl.post("/sat/api/tle", data="garbage")
        assert r.status == 400
        r = await cl.post("/sat/api/tle", data=ISS)
        assert (await r.json())["added"] == [{"catnr": 25544, "name": "ISS (ZARYA)"}]
        r = await cl.post("/sat/api/config", json={"observer": {"lat": 40.4, "lon": -3.7, "alt": 650},
                                                   "sats": {"25544": {"enabled": True}}, "min_el": 10})
        assert r.status == 200
        res = await (await cl.get("/sat/api/passes")).json()
        ps = res["passes"]
        assert len(ps) >= 3 and all(p["catnr"] == 25544 and p["decoder"] == "sstv" and p["freq_hz"] == 145.8e6 for p in ps)
        assert all(p["max_el"] >= 5 and p["note"] and p["los"] > p["aos"] for p in ps)
        assert ps[0]["tle_age_days"] < 1.0 and all(p["aos"] >= ISS_EPOCH for p in ps)
        # offline: nothing was downloaded, TLE info says where the data came from
        info = await (await cl.get("/sat/api/tle")).json()
        assert info["sats"]["25544"]["origin"] == "user"
        # select -> sky/track/doppler detail over the websocket
        ws = await cl.ws_connect("/sat/ws")
        await next_json(ws, {"state"})
        await ws.send_json({"type": "select", "key": ps[0]["key"]})
        d = await next_json(ws, {"detail"})
        assert len(d["sky"]) == 48 and len(d["track"]) > 50 and len(d["doppler"]) == 41
        assert d["doppler"][0][1] > 1000 > -1000 > d["doppler"][-1][1]       # approaching then receding
        # starting a reception that needs the observer / elements fails cleanly and holds nothing
        await ws.send_json({"type": "start", "catnr": 57166})
        e = await next_json(ws, {"error"})
        assert "orbital elements" in e["message"]
        assert not mgr.holds(app)
        await ws.close()


async def co_observer_is_never_written_to_disk(tmp_path):
    mgr, app, shell = make(tmp_path, demo=False)
    async with TestClient(TestServer(shell)) as cl:
        await cl.post("/sat/api/config", json={"observer": {"lat": 12.3456, "lon": 65.4321, "alt": 77}})
    for f in tmp_path.rglob("*"):
        if f.is_file():
            assert b"12.3456" not in f.read_bytes() and b"65.4321" not in f.read_bytes()


async def co_demo_pass_scheduler_decodes_an_sstv_image(tmp_path):
    mgr, app, shell = make(tmp_path, demo=True, speed=30.0)
    async with TestClient(TestServer(shell)) as cl:
        ws = await cl.ws_connect("/sat/ws")
        await next_json(ws, {"state"})
        await ws.send_json({"type": "config", "observer": {"lat": 40.4, "lon": -3.7, "alt": 650},
                            "auto": {"armed": True, "min_el": 20, "record_audio": True}})
        passes = (await next_json(ws, {"passes"}))
        end = time.time() + 20
        while not passes["passes"] and time.time() < end:
            passes = await next_json(ws, {"passes"})
        labels = {p["label"] for p in passes["passes"]}
        assert labels == {"Demo ISS (SSTV)", "Demo NOAA (APT)"} and all(p["auto"] for p in passes["passes"])
        # the scheduler starts the reception by itself (no "start" message), acquires a receiver, decodes, releases it
        st = await next_json(ws, {"state"}, 40)
        seen_running, image_start, rows, done = False, None, 0, None
        end = time.time() + 70
        while time.time() < end and done is None:
            try:
                m = await ws.receive(timeout=2.0)
            except asyncio.TimeoutError:
                continue
            if m.type == aiohttp.WSMsgType.BINARY:
                rows += m.data[:1] == b"R"
                continue
            d = json.loads(m.data)
            if d["type"] == "state" and d["receiver"].get("running"):
                seen_running = True
                assert mgr.holds(app) and d["receiver"]["auto"] is True and d["receiver"]["decoder"] == "sstv"
            elif d["type"] == "image_start":
                image_start = d
            elif d["type"] == "image_done":
                done = d["entry"]
        assert seen_running and image_start["mode"] == "Robot36" and rows >= 100
        assert done["complete"] and done["decoder"] == "sstv" and done["demo"] and done["catnr"] == 90001
        assert done["pass"]["max_el"] > 60 and "recordings" in done and "lat" not in json.dumps(done)
        # the image really is the transmitted test image
        r = await cl.get(f"/sat/api/gallery/{done['files'][0]}")
        img = png.decode_png(await r.read())
        ref = synth.test_image(240, 320)
        assert img.shape == ref.shape and np.abs(img.astype(float) - ref).mean() < 15
        # Doppler tracking retuned the hardware during the pass
        end = time.time() + 40
        while time.time() < end:
            s = await (await cl.get("/sat/api/state")).json()
            if not s["receiver"].get("running") and not mgr.holds(app):
                break
            await asyncio.sleep(0.5)
        assert not mgr.holds(app) and app.status()["reception"] is False                 # receiver given back
        # gallery list / metadata / audio recording / delete
        g = await (await cl.get("/sat/api/gallery")).json()
        assert [x["id"] for x in g] == [done["id"]]
        wav = done["recordings"][0]
        r = await cl.get(f"/sat/api/recordings/{wav}")
        assert r.status == 200 and (await r.read())[:4] == b"RIFF"
        assert (await cl.get("/sat/api/gallery/..%2Fstore.json")).status == 404
        assert (await cl.delete("/sat/api/gallery/..%2F..%2Fx")).status in (404, 405)
        r = await cl.delete(f"/sat/api/gallery/{done['id']}")
        assert r.status == 200
        assert await (await cl.get("/sat/api/gallery")).json() == []
        assert not list((tmp_path / "gal").glob("*.png")) and not list((tmp_path / "gal" / "recordings").glob("*"))
        await ws.close()


async def co_retunes_follow_doppler_and_preemption_stops_the_session(tmp_path):
    mgr, app, shell = make(tmp_path, demo=True, speed=30.0)
    async with TestClient(TestServer(shell)) as cl:
        await cl.post("/sat/api/config", json={"observer": {"lat": 40.4, "lon": -3.7, "alt": 650}})
        ps = (await (await cl.get("/sat/api/passes")).json())["passes"]
        p = next(x for x in ps if x["decoder"] == "sstv")
        # wait for the pass to be in progress, then start by hand
        while app.clock.now() < p["aos"] + 10:
            await asyncio.sleep(0.2)
        r = await cl.post("/sat/api/start", json={"catnr": 90001, "decoder": "sstv"})
        assert r.status == 200
        assert (await cl.post("/sat/api/start", json={"catnr": 90001, "decoder": "sstv"})).status == 400   # one at a time
        sess = app.session
        end = time.time() + 25
        while sess.retunes < 1 and time.time() < end:          # the Doppler curve moves the target by >2 kHz within ~10 s
            await asyncio.sleep(0.3)
        assert sess is not None and mgr.holds(app)
        assert sess.retunes >= 1 and abs(sess.stats["doppler_hz"]) < 3600
        assert abs(sess.hw_center + sess.off0 - sess.stats["target_hz"]) < 2500        # hardware stays within one step
        # another app asks for the only receiver: the pool preempts us and the session ends cleanly
        class Other:
            id, device_pref = "other", None

            async def deactivate(self):
                pass
        await mgr.acquire(Other())
        await asyncio.sleep(0.5)
        assert app.session is None and not mgr.holds(app)
        await mgr.release(Other())


async def co_manual_frequency_reception_without_orbit(tmp_path):
    mgr, app, shell = make(tmp_path, demo=True)
    async with TestClient(TestServer(shell)) as cl:
        r = await cl.post("/sat/api/start", json={"freq_hz": 145.8e6, "decoder": "sstv", "mode": "PD120"})
        assert r.status == 200
        await asyncio.sleep(1.0)
        assert app.session.sat is None and app.session.stats["doppler_hz"] == 0.0
        assert (await cl.post("/sat/api/start", json={"freq_hz": 5.0, "decoder": "sstv"})).status in (400, 409)
        await cl.post("/sat/api/stop")
        assert app.session is None and not mgr.holds(app)
        assert (await cl.post("/sat/api/start", json={"freq_hz": 145.8e6, "decoder": "nope"})).status == 400


def test_ui_page_and_catalogue(tmp_path):
    run(co_ui_page_and_catalogue(tmp_path), 30)

def test_config_validation_and_passes_from_pasted_tle(tmp_path):
    run(co_config_validation_and_passes_from_pasted_tle(tmp_path), 40)

def test_observer_is_never_written_to_disk(tmp_path):
    run(co_observer_is_never_written_to_disk(tmp_path), 30)

def test_demo_pass_scheduler_decodes_an_sstv_image(tmp_path):
    run(co_demo_pass_scheduler_decodes_an_sstv_image(tmp_path), 170)

def test_retunes_follow_doppler_and_preemption_stops_the_session(tmp_path):
    run(co_retunes_follow_doppler_and_preemption_stops_the_session(tmp_path), 80)

def test_manual_frequency_reception_without_orbit(tmp_path):
    run(co_manual_frequency_reception_without_orbit(tmp_path), 40)


def test_classifier_suggests_sat_only_for_satellite_frequencies():
    from websdr.apps.sweep.classify import suggest
    has = lambda f, bw=None: any(s["app"] == "sat" for s in suggest(f, bw, None, limit=10))
    assert has(137.9e6, 40e3) and has(137.1e6) and has(145.800e6, 12e3)
    assert not has(145.5e6) and not has(144.8e6) and not has(100e6) and not has(433.92e6) and not has(390e6)
