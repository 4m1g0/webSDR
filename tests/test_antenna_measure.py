"""Field test of antennas: levels of known signals, patterns with a known answer, the store, and a whole test over HTTP."""
import asyncio
import json
import math

import numpy as np
import pytest
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.antennas import measure
from websdr.apps.antennas.app import AntennasApp
from websdr.apps.antennas.measure import LevelMeter, Take, Tests, results, to_csv
from websdr.apps.lora import synth
from websdr.device import DeviceManager
from websdr.server import create_shell

FS = 1_024_000


def noise(n, db, seed=1):
    r = np.random.default_rng(seed)
    return ((r.standard_normal(n) + 1j * r.standard_normal(n)) * 10 ** (db / 20) / 2 ** 0.5).astype(np.complex64)


def take(x, mode, off, bw, **k):
    m, t = LevelMeter(FS, off, bw), Take(mode, **k)
    for i in range(0, len(x), 102_400):
        t.feed(m.process(x[i:i + 102_400]))
    return t.result


@pytest.mark.parametrize("db", [-10, -40, -62])
def test_level_of_a_carrier(db):
    n = int(2.6 * FS)
    x = noise(n, -45) + 10 ** (db / 20) * np.exp(2j * np.pi * -203e3 * np.arange(n) / FS).astype(np.complex64)       # noise: -60.3 dB in 30 kHz
    r = take(x, "continuous", -200e3, 30e3)
    assert abs(r["level_db"] - db) < 0.4 and abs(r["snr_db"] - (db + 60.3)) < 0.6 and not r["below"] and not r["clipped"]


def test_nothing_overload_and_a_level_that_moves():
    n = int(2.6 * FS)
    assert take(noise(n, -45), "continuous", -200e3, 30e3)["below"]
    t = np.arange(n) / FS
    c = np.exp(2j * np.pi * -200e3 * t).astype(np.complex64)
    y = 1.5 * c
    assert take(np.clip(y.real, -1, 1) + 1j * np.clip(y.imag, -1, 1), "continuous", -200e3, 30e3)["clipped"]
    assert take(noise(n, -45) + c * 0.1 * (1 + 0.5 * np.sin(2 * np.pi * 0.7 * t)), "continuous", -200e3, 30e3)["spread_db"] > 3


def test_messages_of_others_do_not_change_the_level():
    n = int(2.6 * FS)
    c = 0.01 * np.exp(2j * np.pi * -200e3 * np.arange(n) / FS).astype(np.complex64)
    c[FS:FS + FS // 2] *= 10
    r = take(noise(n, -45) + c, "continuous", -200e3, 30e3)
    assert abs(r["level_db"] + 40) < 0.4 and r["spread_db"] > 3           # right, and told


@pytest.mark.parametrize("db", [-15, -45])
def test_level_of_lora_messages(db):
    p = synth.modulate(b"beacon", 7, 125000, FS, cfo=2000.0, fc=868.1e6)
    x = noise(int(6 * FS), -45)                                           # -54.1 dB in 125 kHz
    for k, extra in enumerate((0, 0, 0)):
        a = int((0.7 + 1.5 * k) * FS)
        x[a:a + len(p)] += p * 10 ** ((db + extra) / 20) * np.exp(2j * np.pi * -200e3 * np.arange(len(p)) / FS).astype(np.complex64)
    r = take(x, "bursts", -200e3, 150e3)
    assert r["count"] == 3 and abs(r["level_db"] - db) < 0.7 and r["spread_db"] < 1


def test_bursts_that_never_come():
    r = take(noise(3 * FS, -45), "bursts", -200e3, 150e3, timeout_s=2)
    assert r["below"] and r["count"] == 0
    c = np.exp(2j * np.pi * -200e3 * np.arange(5 * FS) / FS).astype(np.complex64) * 0.1
    assert abs(take(noise(5 * FS, -45) + c, "bursts", -200e3, 150e3)["level_db"] + 20) < 0.3    # a carrier does not make it wait a minute


# ---------------------------------------------------------------- patterns
def point(v, **k):
    return {"level_db": v, "snr_db": 30, "spread_db": 0.2, "below": False, "clipped": False, "count": 1, **k}


def make(n=12, method="turn"):
    t = Tests()
    return t, t.add({"name": "x", "freq_hz": 868e6, "positions": n, "method": method})


def fill(tests, t, f, **k):
    r = tests.add_run(t["id"], {"name": "a", **k})
    for i in range(t["positions"]):
        tests.record(t["id"], r["id"], i, point(f(measure.angle_of(t, i))))
    return r


def beam(a, peak=0, floor=-20):
    return max(floor, -12 * ((((a - peak) + 180) % 360 - 180) / 60) ** 2)          # 60 degrees wide


def test_pattern_and_gain_against_the_reference():
    s, t = make(24)
    fill(s, t, lambda a: -40 + (0.8 if a % 30 else -0.8), reference_dbi=2.15)     # ripple of the site
    fill(s, t, lambda a: -33 + beam(a))
    ref, r = (x["results"] for x in results(t)["runs"])
    assert ref["omni"] and abs(ref["main_db"] + 40) < 0.2 and ref["variation_db"] == 1.6 and ref["gain_dbi"] == 2.1
    assert not r["omni"] and r["peak_angle"] == 0 and abs(r["beam_deg"] - 60) <= 3 and r["front_back_db"] == 20 and abs(r["gain_dbi"] - 9.15) < 0.3


@pytest.mark.parametrize("method, sign", [("turn", -1), ("walk", 1)])
def test_side_of_the_pattern(method, sign):
    """Turned 90 degrees to the right, the antenna receives through its left side."""
    s, t = make(4, method)
    r = s.add_run(t["id"], {"name": "a"})
    for i, v in enumerate((-10, -3, -10, -30)):
        s.record(t["id"], r["id"], i, point(v))
    assert results(t)["runs"][0]["results"]["peak_angle"] == (sign * 90) % 360


def test_doubtful_results_are_told():
    s, t = make(4)
    r = s.add_run(t["id"], {"name": "a"})
    for i, v in enumerate((-10, -30, -40, -30)):
        s.record(t["id"], r["id"], i, point(v, below=i == 2, spread_db=5 if i == 1 else 0))
    s.record(t["id"], r["id"], "check", point(-13))
    x = results(t)["runs"][0]["results"]
    assert x["front_back_min"] and x["drift_db"] == -3 and x["beam_deg"] is None and len(x["warnings"]) == 3
    q = fill(s, t, lambda a: 0.0, reference_dbi=2.15)
    q["points"]["1"]["clipped"] = True                                    # an overloaded reference would give false gains
    d = results(t)
    assert d["reference"] is None and d["runs"][0]["results"]["gain_dbi"] is None and d["runs"][1]["results"]["relative_db"] is None
    assert not results({**t, "runs": [{**r, "points": {"0": point(-3)}}]})["runs"][0]["results"]["complete"]


# ---------------------------------------------------------------- store
def test_store(tmp_path):
    f = tmp_path / "t.json"
    s = Tests(f)
    for bad in ({}, {"name": "x"}, {"name": "x", "freq_hz": 1}, {"name": "x", "freq_hz": 1e8, "positions": 7}, {"name": "x", "freq_hz": 1e8, "gain": None},
                {"name": "x", "freq_hz": 1e8, "mode": []}, {"name": "x", "freq_hz": True}, {"name": "x", "freq_hz": 1e8, "positions": True}):
        with pytest.raises(ValueError):
            s.add(bad)
    t = s.add({"name": "Field", "freq_hz": 868.1e6, "positions": 1})
    s.update(t["id"], {"gain": 10})
    r = s.add_run(t["id"], {"name": '=cmd"x'})
    s.record(t["id"], r["id"], 0, point(-20))
    s.update(t["id"], {"name": "Hill", "gain": 10.0})
    with pytest.raises(ValueError, match="new test"):
        s.update(t["id"], {"gain": 20})
    again = Tests(f)
    assert again.items == s.items and results(again.get(t["id"]))["runs"][0]["results"]["main_db"] == -20
    assert to_csv(t).splitlines()[1].startswith('"cmd""x",0,0,-20')
    for text in ("{", '{"tests": [{"id": "a"}]}'):
        f.write_text(text)
        d = Tests(f)
        assert d.items == {} and "damaged" in d.problem and list(tmp_path.glob("t.json.damaged-*"))


# ---------------------------------------------------------------- the whole thing, with a demo receiver
def test_a_field_test_over_http(monkeypatch):
    monkeypatch.setattr(measure.Take, "__init__", (lambda f: lambda self, mode, **k: f(self, mode, seconds=0.4, skip_s=0.1))(measure.Take.__init__))

    async def go():
        m = DeviceManager.demo(1)
        app = AntennasApp(m, demo=True)

        def carrier(center, fs, idx):
            return (0.005 * np.exp(2j * np.pi * (np.mod((868.3e6 - center) * idx, fs) / fs))).astype(np.complex64)
        make_dev = m.slots[0].make

        def dev():
            d = make_dev()
            d.extra_signals.append(carrier)
            return d
        m.slots[0].make = dev
        async with TestClient(TestServer(create_shell([app], m))) as c:
            async def call(method, path, status=200, **k):
                r = await c.request(method, "/antennas/api/tests" + path, **k)
                assert r.status == status, await r.text()
                return await r.json()
            t = await call("POST", "", 201, json={"name": "Demo", "freq_hz": 868.3e6, "positions": 4})
            p = "/" + t["id"]
            ref = (await call("POST", p + "/runs", 201, json={"name": "Dipole", "reference_dbi": 2.15}))["run"]
            await call("POST", f"{p}/runs/{ref}/measure", 503, json={"position": 0})        # not open
            assert not m.holds(app)
            ws = await c.ws_connect("/antennas/ws")
            assert not m.holds(app)                                       # looking at the page takes no receiver
            await call("POST", p + "/open", json={})
            assert m.holds(app) and app.status()["running"]
            await asyncio.sleep(0.3)
            await call("PUT", p, json={"gain": 12})
            assert app.device.gain == 12 and app.device.center_hz == 868.5e6
            assert 0 <= (await call("POST", p + "/autogain", json={}))["gain"] <= 49
            for bad in (4, -1, "0", None, True, 1.5):
                await call("POST", f"{p}/runs/{ref}/measure", 400, json={"position": bad})
            beam_id = (await call("POST", p + "/runs", 201, json={"name": "Beam"}))["run"]
            for rid in (ref, beam_id):
                for i in (0, 1, 2, 3, "check"):
                    d = await call("POST", f"{p}/runs/{rid}/measure", json={"position": i})
            want = measure.demo_gain_db({"name": "Beam", "reference_dbi": None}, 0)
            a, b = (r["results"] for r in d["runs"])
            assert a["omni"] and a["gain_dbi"] == 2.1 and abs(b["gain_dbi"] - want) < 0.4 and b["peak_angle"] == 0 and abs(b["drift_db"]) < 0.5
            assert d["locked"]
            await call("PUT", p, 400, json={"gain": 30})
            assert (await c.get(f"/antennas/api/tests{p}/csv")).status == 200
            seen = set()
            while not {"state", "level"} <= seen:
                x = await ws.receive(timeout=3)
                if isinstance(x.data, str):
                    seen.add(json.loads(x.data)["type"])
            # a second one at the same time, a cancelled one, and the receiver lost half way
            f = asyncio.ensure_future(call("POST", f"{p}/runs/{beam_id}/measure", 503, json={"position": 0}))
            await asyncio.sleep(0.05)
            await call("POST", f"{p}/runs/{beam_id}/measure", 409, json={"position": 1})
            await call("POST", "/cancel", json={})
            assert "cancelled" in (await f)["error"]
            f = asyncio.ensure_future(call("POST", f"{p}/runs/{beam_id}/measure", 503, json={"position": 0}))
            await asyncio.sleep(0.05)
            await app.deactivate()
            assert "receiver" in (await f)["error"]
            await call("POST", p + "/open", json={})
            await call("POST", "/close", json={})
            assert not m.holds(app) and app.error is None
            await call("DELETE", p)
            await call("GET", p, 404)
            await ws.close()
    asyncio.run(go())


def test_demo_patterns_are_what_they_say():
    assert measure.demo_gain_db({"name": "a", "reference_dbi": 2.15}, 77) == 2.15
    g = [measure.demo_gain_db({"name": "Yagi", "reference_dbi": None}, a) for a in range(0, 360, 10)]
    assert max(g) == g[0] and g[0] - g[18] > 10 and math.isfinite(min(g))
