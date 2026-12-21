"""ADS-B: Mode S layer (CRC, CPR, field decoding), 2 MS/s demodulator, demo traffic and the app end to end."""
import asyncio
import json
import time

import numpy as np
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.adsb import modes
from websdr.apps.adsb.app import AdsbApp
from websdr.apps.adsb.demod import FS, ModeSReceiver
from websdr.apps.adsb.synth import (AdsbDemo, cpr_encode, encode_airborne_pos, encode_df4, encode_df5, encode_df11,
                                    encode_ident, encode_surface_pos, encode_velocity, modulate)
from websdr.apps.adsb.tracker import Tracker, haversine_km
from websdr.device import DeviceManager, SyntheticDevice

EVEN = bytes.fromhex("8D40621D58C382D690C8AC2863A7")
ODD = bytes.fromhex("8D40621D58C386435CC412692AD6")
KLM = bytes.fromhex("8D4840D6202CC371C32CE0576098")


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


# ----------------------------------------------------------------------------------------------- mode S layer
def test_crc_and_published_frames():
    for m in (EVEN, ODD, KLM):
        assert modes.remainder(m) == 0
    assert modes.remainder(EVEN[:-1] + bytes([EVEN[-1] ^ 1])) != 0
    # the encoder reproduces the published frames bit for bit
    assert encode_airborne_pos(0x40621D, 38000, 52.2572, 3.91937, False) == EVEN
    assert encode_ident(0x4840D6, "KLM1023", "A0") == KLM


def test_cpr_known_answer():
    e, o = modes.decode_frame(EVEN), modes.decode_frame(ODD)
    assert (e["lat_cpr"], e["lon_cpr"], o["lat_cpr"], o["lon_cpr"]) == (93000, 51372, 74158, 50194)
    assert e["alt"] == 38000 and e["tc"] == 11 and not e["odd"] and o["odd"]
    lat, lon = modes.cpr_global(93000, 51372, 74158, 50194, odd_latest=False)    # the published example (even latest)
    assert abs(lat - 52.2572) < 1e-4 and abs(lon - 3.91937) < 1e-4
    lat, lon = modes.cpr_global(93000, 51372, 74158, 50194, odd_latest=True)
    assert abs(lat - 52.26578) < 1e-4 and abs(lon - 3.93891) < 1e-4
    # local decode with a reference ~ 20 km away reproduces both
    for f in (e, o):
        lat, lon = modes.cpr_local(f["lat_cpr"], f["lon_cpr"], f["odd"], 52.3, 4.0)
        assert abs(lat - 52.26) < 0.02 and abs(lon - 3.93) < 0.03
    assert modes.cpr_nl(0) == 59 and modes.cpr_nl(87) == 2 and modes.cpr_nl(88) == 1 and modes.cpr_nl(52.2572) == 36


def test_cpr_encode_decode_roundtrip_grid():
    rng = np.random.default_rng(3)
    for _ in range(300):
        lat, lon = rng.uniform(-80, 80), rng.uniform(-179, 179)
        e, o = cpr_encode(lat, lon, False), cpr_encode(lat, lon, True)
        r = modes.cpr_global(e[0], e[1], o[0], o[1], odd_latest=bool(rng.integers(2)))
        if r is None:                                   # pair straddling a zone boundary: must be rejected, never wrong
            continue
        assert abs(r[0] - lat) < 3e-4 and abs(((r[1] - lon + 180) % 360) - 180) < 5e-4
        l1 = modes.cpr_local(*e, False, lat + 0.5, lon + 0.5)
        assert abs(l1[0] - lat) < 3e-4 and abs(l1[1] - lon) < 5e-4


def test_single_bit_correction_and_two_bit_weak():
    for i in (5, 17, 40, 70, 95, 111):
        bad = modes.flip(EVEN, i)
        assert modes.decode_frame(bad, lambda a: True, fix_bits=0) is None
        assert modes.decode_frame(bad, None, fix_bits=1) is None                 # unknown address: not trusted
        f = modes.decode_frame(bad, lambda a: a == 0x40621D, fix_bits=1)
        assert f and f["corrected"] == 1 and f["raw"] == EVEN.hex().upper()
    bad = modes.flip(modes.flip(EVEN, 30), 77)
    assert modes.decode_frame(bad, lambda a: True, fix_bits=1) is None
    f = modes.decode_frame(bad, lambda a: True, fix_bits=2, weak=[3, 30, 77, 100])
    assert f and f["corrected"] == 2 and f["raw"] == EVEN.hex().upper()
    assert modes.decode_frame(bad, lambda a: True, fix_bits=2, weak=[3, 4, 5]) is None


def test_field_decoding():
    k = modes.decode_frame(KLM)
    assert k["kind"] == "ident" and k["callsign"] == "KLM1023" and k["category"] == "A0"
    v = modes.decode_frame(encode_velocity(0x123456, 450, 123, -640))
    assert abs(v["gs"] - 450) < 1.5 and abs(v["track"] - 123) < 0.5 and v["vrate"] == -640
    v = modes.decode_frame(encode_velocity(0x123456, 120, 300, 1500))
    assert abs(v["gs"] - 120) < 1.5 and abs(v["track"] - 300) < 1 and v["vrate"] == 1472 + 64 * 0 or abs(v["vrate"] - 1500) <= 32
    known = lambda a: True
    d4 = modes.decode_frame(encode_df4(0xABCDEF, 35000), known)
    assert d4["kind"] == "alt" and d4["alt"] == 35000 and d4["icao"] == "ABCDEF"
    for sq in ("7700", "1200", "0000", "7500", "4567"):
        d5 = modes.decode_frame(encode_df5(0xABCDEF, sq), known)
        assert d5["kind"] == "squawk" and d5["squawk"] == sq
    d11 = modes.decode_frame(encode_df11(0xABCDEF))
    assert d11["kind"] == "allcall" and d11["icao"] == "ABCDEF"
    assert modes.decode_frame(encode_df4(0xABCDEF, 35000), lambda a: False) is None        # AP overlay needs a known address
    s = modes.decode_frame(encode_surface_pos(0x123456, 40, 90.0, 52.0, 4.0, False))
    assert s["kind"] == "surface" and abs(s["track"] - 90) < 3 and s["gs"] is not None and 10 < s["gs"] < 20


def test_tracker_global_local_and_emergency():
    tr = Tracker(home=(52.3, 4.0))
    lat0, lon0 = 52.2572, 3.91937
    for i, (odd, t) in enumerate(((False, 100.0), (True, 100.5))):
        f = modes.decode_frame(encode_airborne_pos(0x40621D, 38000, lat0, lon0, odd))
        f["rssi_dbfs"] = -20.0
        tr.ingest(f, t)
    a = tr.aircraft["40621D"]
    assert abs(a.lat - lat0) < 1e-3 and abs(a.lon - lon0) < 1e-3 and a.alt == 38000
    assert abs(a.dist - haversine_km(52.3, 4.0, lat0, lon0)) < 0.01 and tr.max_range > 5
    tr.ingest(modes.decode_frame(encode_df5(0x40621D, "7700"), lambda x: True), 101.0)
    assert tr.emergencies and tr.emergencies[0]["squawk"] == "7700"
    # a wildly wrong position (CPR mis-decode) is rejected
    a.even = a.odd = None
    f = modes.decode_frame(encode_airborne_pos(0x40621D, 38000, 10.0, 100.0, False))
    tr.ingest(f, 101.2)
    assert abs(a.lat - lat0) < 1e-3
    assert tr.snapshot(101.5)[0]["hex"] == "40621d"
    assert tr.snapshot(400.0) == []                                          # expired


# ----------------------------------------------------------------------------------------------- demodulator
def _render(d, a, b):
    y = d.render(1090e6, FS, np.arange(a, b))
    return np.zeros(b - a, np.complex64) if y is None else y


def _frames(iq, **kw):
    rx = ModeSReceiver(**kw)
    return rx, rx.process(iq, now=1000.0)


def test_roundtrip_noiseless_all_sample_phases():
    msgs = [EVEN, ODD, KLM, encode_df11(0x40621D), encode_velocity(0x40621D, 400, 45, 0), encode_df5(0x40621D, "2000"),
            encode_df4(0x40621D, 12000)]
    for off in (0.0, 0.1, 0.25, 0.4, 0.5, 0.6, 0.75, 0.9):
        iq = modulate(msgs, amp=0.5, gap_us=400, offset_us=off, cfo=7000)
        rx, fr = _frames(iq)
        assert [f["raw"] for f in fr] == [m.hex().upper() for m in msgs], f"offset {off}"


def test_noise_robustness_report():
    """Decode rate against SNR (sparse traffic, random sample phase, SNR = pulse amplitude / noise rms per sample).

    At 2 MS/s the Manchester energy sits exactly at Nyquist, so the sample phase matters: at the worst phase the pulse/gap
    contrast nearly vanishes and so ~10 % of the phases are blind (a frame is lost whatever the SNR; messages repeat several times per second)."""
    rng = np.random.default_rng(11)
    msgs = [encode_airborne_pos(0x40621D, 20000 + 25 * i, 52.0 + 0.001 * i, 4.0, bool(i & 1)) for i in range(40)]
    rates = {}
    for snr_db in (40, 34, 30, 26, 20):
        noise = 0.5 * 10 ** (-snr_db / 20)
        n = 0
        for rep in range(10):
            iq = modulate(msgs, amp=0.5, gap_us=500, noise=noise, offset_us=float(rng.uniform(0, 0.5)), seed=rep)
            n += len(_frames(iq)[1])
        rates[snr_db] = n / (10 * len(msgs))
    print("decode rate vs SNR (dB):", rates)
    assert rates[40] > 0.8 and rates[34] > 0.7 and rates[26] > 0.4
    assert rates[40] >= rates[26] >= rates[20]


def test_no_false_frames_in_noise():
    rng = np.random.default_rng(2)
    n = 2_000_000
    iq = ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.05).astype(np.complex64)
    rx, fr = _frames(iq, fix_bits=1)
    assert fr == []
    assert rx.stats["candidates"] >= 0


def test_chunk_boundary_independence():
    rng = np.random.default_rng(5)
    msgs = [encode_airborne_pos(0x40621D, 30000, 52.0 + 0.01 * i, 4.0, bool(i & 1)) for i in range(30)] + [KLM, encode_df11(0x40621D)]
    iq = modulate(msgs, amp=0.4, gap_us=130, noise=0.01, offset_us=0.2)           # dense on purpose: back to back traffic
    rx0, ref = _frames(iq)
    assert len(ref) >= 25
    for sizes in ((997,), (4096,), (1, 5000, 33, 12345), (131072,)):
        rx = ModeSReceiver()
        out, i, k = [], 0, 0
        while i < len(iq):
            n = sizes[k % len(sizes)] if len(sizes) > 1 else int(rng.integers(max(1, sizes[0] // 2), sizes[0] * 2))
            out += rx.process(iq[i:i + n], now=1000.0)
            i += n
            k += 1
        assert [(f["sample"], f["raw"]) for f in out] == [(f["sample"], f["raw"]) for f in ref], sizes


def test_error_correction_through_the_chain():
    msgs = [modes.flip(EVEN, 40), modes.flip(ODD, 90)]
    iq = modulate([EVEN, KLM] + msgs, amp=0.5, gap_us=300)       # known address first (from the clean frames)
    rx, fr = _frames(iq, fix_bits=1)
    assert [f["raw"] for f in fr] == [m.hex().upper() for m in (EVEN, KLM, EVEN, ODD)]
    assert [f["corrected"] for f in fr] == [0, 0, 1, 1]       # the two corrupted frames were repaired (their address is known)
    # flip the bits after the fact: feed raw messages through decode_frame with the receiver's known set
    rx.known[0x40621D] = 1000.0
    f = modes.decode_frame(msgs[1], rx.is_known, 1)
    assert f and f["corrected"] == 1


# ----------------------------------------------------------------------------------------------- synthetic traffic
def test_demo_is_a_pure_function_of_the_sample_index():
    d = AdsbDemo()
    n = 200000
    t0 = 400000
    whole = d.render(1090e6, FS, np.arange(t0, t0 + n))
    parts = np.concatenate([_render(d, a, min(a + 33333, t0 + n)) for a in range(t0, t0 + n, 33333)])
    assert whole is not None and np.allclose(whole, parts, atol=1e-6)
    assert d.render(433e6, FS, np.arange(0, 1000)) is None
    assert np.abs(whole).max() > 0.01


def test_demo_end_to_end_decode_and_positions():
    """Demo traffic -> receiver -> tracker: all 8 aircraft with positions close to the true track."""
    d = AdsbDemo()
    rx, tr = ModeSReceiver(), Tracker(home=(40.4, -3.7))
    rng = np.random.default_rng(1)
    n, secs = 131072, 12
    for k in range(int(secs * FS / n)):
        idx = np.arange(k * n, (k + 1) * n)
        x = ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * (0.01 / np.sqrt(2))).astype(np.complex64)
        x += _render(d, idx[0], idx[-1] + 1)
        t = k * n / FS
        for f in rx.process(x, now=t):
            tr.ingest(f, t)
    t_end = int(secs * FS / n) * n / FS
    snap = {a["hex"]: a for a in tr.snapshot(t_end, False)}
    assert len(snap) == 8, snap.keys()
    for i, p in enumerate(d.planes):
        a = snap["%06x" % p.icao]
        lat, lon, alt, gs, trk, vr, dist = p.state(t_end, d.centre)
        assert a["lat"] is not None and a["flight"] == p.callsign and a["squawk"] is not None
        assert haversine_km(a["lat"], a["lon"], lat, lon) < 15, (p.callsign, a["lat"], a["lon"], lat, lon)   # ~ distance flown in a few s
        assert abs(a["alt_baro"] - alt) < 500 and abs(a["gs"] - gs) < 3
    assert rx.stats["df"].get(17, 0) > 100 and rx.stats["df"].get(11, 0) > 5 and rx.stats["df"].get(4, 0) > 5
    assert tr.cpr_global_ok > 20 and tr.cpr_rejected == 0


def test_demod_cpu_load_report():
    d = AdsbDemo()
    rx = ModeSReceiver()
    rng = np.random.default_rng(1)
    n = 131072
    for k in range(30):
        idx = np.arange(k * n, (k + 1) * n)
        x = ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.007).astype(np.complex64) + _render(d, idx[0], idx[-1] + 1)
        rx.process(x, now=k * 0.065)
    load = rx.cpu_fraction()
    print("demod+decode CPU: %.1f %% of one core at 2 MS/s" % (100 * load))
    assert load < 0.4


# ----------------------------------------------------------------------------------------------- app end to end
class Env:
    def __init__(self):
        self.app = AdsbApp(None)
        self.manager = DeviceManager(self._factory)
        self.app.manager = self.manager

    def _factory(self):
        dev = SyntheticDevice()
        self.app.demo_install(dev)
        return dev

    async def __aenter__(self):
        main = web.Application()
        main.add_subapp("/adsb/", self.app.subapp())
        self.client = TestClient(TestServer(main))
        await self.client.start_server()
        return self

    async def __aexit__(self, *exc):
        await self.app.shutdown()
        await self.client.close()


async def collect(ws, seconds, until=None):
    msgs = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            m = await ws.receive(timeout=max(0.05, end - time.monotonic()))
        except asyncio.TimeoutError:
            break
        if m.type != WSMsgType.TEXT:
            break
        msgs.append(json.loads(m.data))
        if until and until(msgs):
            break
    return msgs


def test_app_end_to_end():
    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/adsb/ws")
            await ws.send_json({"type": "home", "lat": 40.4, "lon": -3.7})
            await ws.send_json({"type": "raw", "enabled": True})
            msgs = await collect(ws, 40, lambda m: any(x["type"] == "aircraft" and sum(1 for a in x["aircraft"] if a["lat"] is not None) >= 6 for x in m)
                                 and any(x["type"] == "message" for x in m))
            msgs += await collect(ws, 1.5)
            st = [m for m in msgs if m["type"] == "state"][-1]
            assert st["hardware"]["sample_rate"] == 2000000 and st["hardware"]["center_hz"] == 1090e6
            assert st["hardware"]["kind"] == "synthetic" and st["home"] == [40.4, -3.7]
            ac = [m for m in msgs if m["type"] == "aircraft"][-1]["aircraft"]
            assert sum(1 for a in ac if a["lat"] is not None) >= 6
            a = [x for x in ac if x["lat"] is not None][0]
            assert {"hex", "flight", "alt_baro", "gs", "track", "lat", "lon", "seen", "messages", "rssi", "distance_km", "bearing", "trail"} <= set(a)
            assert any(m["type"] == "message" and len(m["raw"]) in (14, 28) for m in msgs)
            assert st["stats"]["messages"] > 20 and st["stats"]["df"].get("17", 0) > 5
            # commands and validation
            await ws.send_json({"type": "filter", "min_alt": 30000})
            await ws.send_json({"type": "fix", "bits": 7})
            await ws.send_json({"type": "nope"})
            await ws.send_json({"type": "home", "lat": 99, "lon": 0})
            m2 = await collect(ws, 10, lambda m: sum(1 for x in m if x["type"] == "error") >= 3)
            assert sum(1 for x in m2 if x["type"] == "error") == 3
            m3 = await collect(ws, 6, lambda m: any(x["type"] == "aircraft" and x["aircraft"] and all(a["alt_baro"] >= 30000 for a in x["aircraft"]) for x in m))
            assert any(x["type"] == "aircraft" and x["aircraft"] and all(a["alt_baro"] >= 30000 for a in x["aircraft"]) for x in m3)
            r = await e.client.get("/adsb/api/aircraft.json")
            j = await r.json()
            assert j["aircraft"] and "hex" in j["aircraft"][0] and j["messages"] > 20
            r = await e.client.get("/adsb/api/aircraft.csv")
            assert (await r.text()).splitlines()[0].startswith("hex,flight")
            r = await e.client.get("/adsb/api/stats")
            assert (await r.json())["aircraft"] >= 6
            assert (await e.client.get("/adsb/api/status")).status == 200
            assert (await e.client.get("/adsb/")).status in (200, 503)
            await ws.close()
    run(go())
