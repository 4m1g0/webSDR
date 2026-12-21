import asyncio

from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.sweep.app import SweepApp
from websdr.apps.sweep.classify import is_ambiguous, suggest
from websdr.device import DeviceManager


def top(f, bw=None, duty=None):
    s = suggest(f, bw, duty)
    return s[0]["app"], s[0]["mode"]


def test_band_plan_suggestions():
    assert top(100.1e6, 180e3, 100) == ("fm", "wfm")
    assert top(125.0e6, 8e3, 40) == ("fm", "am")
    assert top(145.5e6, 12e3, 30) == ("fm", "nfm")
    assert top(144.8e6, 12e3, 5)[0] == "aprs"
    assert top(420.15e6, 25e3, 100)[0] == "tetra"
    assert top(390.0e6, 25e3, 100)[0] == "tetra"
    assert top(420.3e6, 12e3, 60) == ("fm", "nfm")           # narrow in the TETRA band: analogue
    assert top(433.92e6, 20e3, 5)[0] == "ism"
    assert top(868.1e6, 125e3, 10)[0] == "lora"
    assert top(1090e6, 2e6, 3)[0] == "adsb"


def test_ambiguity_offers_several_options():
    s = suggest(420.15e6, 25e3, 40)                          # TETRA or analogue PMR: show both
    apps = {(x["app"], x["mode"]) for x in s if x["score"] >= 0.25}
    assert ("tetra", None) in apps and ("fm", "nfm") in apps
    s = suggest(868.1e6, 40e3, 50)                           # narrow in 868: sensor or LoRa
    assert {x["app"] for x in s} >= {"ism", "lora"}
    assert not is_ambiguous(suggest(100.1e6, 180e3, 100))


def test_non_openable_labels_and_fallback():
    s = suggest(940e6, 200e3, 100)
    assert s[0]["app"] is None and "GSM" in s[0]["label"]
    s = suggest(300e6, 12e3, 50)                             # unknown band: falls back on the bandwidth
    assert s and s[0]["app"] == "fm" and s[0]["mode"] == "nfm"


def test_suggest_endpoint():
    async def go():
        app = SweepApp(DeviceManager.demo(1))
        c = TestClient(TestServer(app.subapp()))
        await c.start_server()
        try:
            r = await c.get("/api/suggest", params={"freq": "420150000", "bw": "25000"})
            j = await r.json()
            assert r.status == 200 and j["suggestions"][0]["app"] == "tetra"
            assert (await c.get("/api/suggest")).status == 400
        finally:
            await c.close()
    asyncio.run(go())
