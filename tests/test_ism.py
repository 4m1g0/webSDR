"""433 MHz sensors: slicers, every decoder (encode -> pulses -> decode and encode -> IQ -> detector -> decode), checksum
rejection, noise robustness, unknown-protocol analysis, chunk independence, demo schedule and the app end to end."""
import asyncio
import json
import time

import numpy as np
import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.ism import synth
from websdr.apps.ism.analyzer import analyze, clusters
from websdr.apps.ism.app import IsmApp
from websdr.apps.ism.decoders import DECODERS, decode_burst, decode_train, try_all
from websdr.apps.ism.dsp import BurstDetector, ChannelFilter
from websdr.apps.ism.pulses import PulseTrain, crc8, slice_pcm, slice_ppm, slice_pwm
from websdr.device import DeviceManager, SyntheticDevice


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


def ook(pairs):
    return PulseTrain.from_pairs(pairs)


# ------------------------------------------------------------------------------------------------ pure decoders
CASES = [
    ("Nexus-TH", lambda: synth.nexus(62, 2, -3.4, 46), {"temperature_C": -3.4, "humidity": 46, "battery_ok": True}, 62, 2),
    ("Prologue-TH", lambda: synth.prologue(0x95, 3, 15.2, 66), {"temperature_C": 15.2, "humidity": 66}, 0x95, 3),
    ("Acurite-609TXC", lambda: synth.acurite609(0x4E, -12.3, 40), {"temperature_C": -12.3, "humidity": 40}, 0x4E, None),
    ("LaCrosse-TX", lambda: synth.lacrosse_tx(21, "temp", 18.4), {"temperature_C": 18.4}, 21, None),
    ("LaCrosse-TX", lambda: synth.lacrosse_tx(21, "hum", 61), {"humidity": 61.0}, 21, None),
    ("Fineoffset-WH2", lambda: synth.fineoffset_wh2(0xB3, -6.8, 78), {"temperature_C": -6.8, "humidity": 78}, 0xB3, None),
    ("Fineoffset-WH5", lambda: synth.fineoffset_wh2(0xB3, 6.8, 255, wh5=True), {"temperature_C": 6.8}, 0xB3, None),
    ("Generic-Remote", lambda: synth.ev1527(0x6B1A4, 0x5), {"address": "6B1A4", "data": "0101"}, "6B1A4", None),
    ("Oregon-THGR228N", lambda: synth.oregon_thgr(0x5A, 2, 23.1, 52), {"temperature_C": 23.1, "humidity": 52}, 0x5A, 2),
    ("Oregon-THGR122N", lambda: synth.oregon_thgr(0x5A, 1, -3.1, 52, wh68=False), {"temperature_C": -3.1, "humidity": 52}, 0x5A, 1),
    ("Hideki-TS04", lambda: synth.hideki_ts04(7, 1, 12.6, 58), {"temperature_C": 12.6, "humidity": 58, "battery_ok": True}, 7, 1),
    ("Hideki-Temperature", lambda: synth.hideki_ts04(7, 5, -2.6, 0, temp_only=True), {"temperature_C": -2.6}, 7, 5),
]


@pytest.mark.parametrize("model,build,fields,sid,chan", CASES, ids=[c[0] + str(i) for i, c in enumerate(CASES)])
def test_decoder_roundtrip(model, build, fields, sid, chan):
    r = decode_train(ook(build()), "ook")
    assert r is not None, model
    assert r["model"] == model and r["id"] == sid and r["channel"] == chan
    for k, v in fields.items():
        assert r["fields"][k] == v, (k, r["fields"])
    assert r["repeats"] >= 1


def test_wh25_fsk_roundtrip():
    pairs, pre = synth.fineoffset_wh25(0x1D, -4.5, 41, 1002.3, battery_ok=False)
    r = decode_train(PulseTrain.from_pairs(pairs, fsk=True), "fsk")
    assert r["model"] == "Fineoffset-WH25" and r["id"] == 0x1D
    assert r["fields"] == {"battery_ok": False, "temperature_C": -4.5, "humidity": 41, "pressure_hPa": 1002.3}


def _flip_gap(pairs, idx):
    """Flip one data bit of a PPM frame (changes one gap)."""
    p = list(pairs)
    a, g = p[idx]
    p[idx] = (a, 2000.0 if g < 1500 else 1000.0)
    return p


def test_checksum_failure_rejected():
    # PPM frames: corrupt the same bit in all repeats -> identical rows, but the checksum/sanity must fail
    p = synth.acurite609(0x4E, 19.7, 40, repeats=3)
    n = 41
    for r in range(3):
        p = _flip_gap(p, r * n + 12)
    assert decode_train(ook(p), "ook") is None
    # LaCrosse parity/checksum
    q = synth.lacrosse_tx(21, "temp", 18.4)
    q = [(550 if w > 1000 else 1400, g) if i % 44 == 20 else (w, g) for i, (w, g) in enumerate(q)]
    assert decode_train(ook(q), "ook") is None
    # WH2 CRC
    w = synth.fineoffset_wh2(0xB3, 6.8, 78)
    w = [(544 if x > 1000 else 1524, g) if i % 48 == 30 else (x, g) for i, (x, g) in enumerate(w)]
    assert decode_train(ook(w), "ook") is None
    # Hideki parity / CRC
    h = synth.hideki_ts04(7, 1, 12.6, 58, repeats=1)
    assert decode_train(ook(h), "ook") is not None
    bad = list(h)
    bad[40] = (bad[40][0] + 520, bad[40][1]) if bad[40][0] < 700 else (bad[40][0] - 520, bad[40][1])
    assert decode_train(ook(bad), "ook") is None
    # Oregon v2.1: corrupt one half-bit
    o = synth.oregon_thgr(0x5A, 2, 23.1, 52, repeats=1, flip_bit=33)
    assert decode_train(ook(o), "ook") is None
    # WH25
    pairs, _ = synth.fineoffset_wh25(0x1D, 22.6, 41, 1002.3, repeats=1)
    pairs[8] = (pairs[8][0] + 58 * 2, pairs[8][1])
    assert decode_train(PulseTrain.from_pairs(pairs, fsk=True), "fsk") is None


def test_rubicson_like_rejected_and_unrelated_noise_none():
    rng = np.random.default_rng(3)
    for _ in range(50):
        pairs = [(float(rng.uniform(100, 3000)), float(rng.uniform(100, 5000))) for _ in range(rng.integers(8, 300))]
        for d in DECODERS:
            tr = PulseTrain.from_pairs(pairs, fsk=(d.train == "fsk"))
            assert d.decode_train(tr) is None, d.name


def test_slicers_conventions():
    tr = ook([(500, 1000), (500, 2000), (500, 1000), (500, 4000), (500, 1000)])
    assert slice_ppm(tr, 1000, 2000, gap_limit=3000, reset=5000) == [[0, 1, 0], [0]]
    tr = ook([(544, 1000), (1524, 1000), (544, 5000)])
    assert slice_pwm(tr, 500, 1500, reset=1200) == [[1, 0, 1]]
    assert slice_pcm(PulseTrain.from_pairs([(116, 58), (58, 174)], fsk=True), 58.0) == [[1, 1, 0, 1, 0, 0, 0]]


# ------------------------------------------------------------------------------------------------ IQ chain
def chain(pairs, fs, kind="ook", chunk=0.05, **kw):
    pre_gap = kw.pop("pre_gap_us", 0.0)
    x = synth.render_train(pairs, fs, kind=kind, pre_gap_us=pre_gap, **kw)
    chf = ChannelFilter(fs, 0.0)
    det = BurstDetector(chf.fs_out, freq_hz=433.92e6)
    n = max(64, int(fs * chunk))
    out = []
    for i in range(0, len(x), n):
        out += det.process(chf.process(x[i:i + n]))
    return out


IQ_CASES = [
    ("Nexus-TH", lambda: synth.nexus(62, 1, 21.5, 46, repeats=4)),
    ("Prologue-TH", lambda: synth.prologue(0x95, 3, 15.2, 66)),
    ("Acurite-609TXC", lambda: synth.acurite609(0x4E, 19.7, 40)),
    ("Fineoffset-WH2", lambda: synth.fineoffset_wh2(0xB3, 6.8, 78)),
    ("Generic-Remote", lambda: synth.ev1527(0x6B1A4, 1)),
    ("Oregon-THGR228N", lambda: synth.oregon_thgr(0x5A, 2, 23.1, 52)),
    ("Hideki-TS04", lambda: synth.hideki_ts04(7, 1, 12.6, 58)),
]


@pytest.mark.parametrize("fs", [250000, 1024000, 2400000])
@pytest.mark.parametrize("model,build", IQ_CASES, ids=[c[0] for c in IQ_CASES])
def test_iq_chain_decodes(model, build, fs):
    bursts = chain(build(), fs, f_off=4000.0)
    assert len(bursts) == 1
    r = decode_burst(bursts[0])
    assert r is not None and r["model"] == model
    assert 15 < bursts[0].snr_db < 40


@pytest.mark.parametrize("fs", [250000, 2400000])
def test_iq_chain_fsk_and_lacrosse(fs):
    pairs, pre = synth.fineoffset_wh25(0x1D, 22.6, 41, 1002.3)
    b = chain(pairs, fs, kind="fsk", pre_gap_us=pre, f_off=-6000.0)
    assert len(b) == 1 and b[0].mode == "fsk"
    assert decode_burst(b[0])["model"] == "Fineoffset-WH25"
    bl = chain(synth.lacrosse_tx(21, "temp", 18.4), fs)
    assert len(bl) == 2 and all(decode_burst(x)["fields"]["temperature_C"] == 18.4 for x in bl)


def test_noise_robustness():
    """Decoding must survive moderate SNR: amplitude 0.05 over noise 0.01 (~14 dB in the channel), and fail gracefully at ~5 dB."""
    ok = 0
    for seed in range(4):
        b = chain(synth.nexus(62, 1, 21.5, 46, repeats=6), 250000, amp=0.05, noise=0.01, seed=seed)
        ok += bool(b and (decode_burst(b[0]) or {}).get("model") == "Nexus-TH")
    assert ok == 4
    b = chain(synth.fineoffset_wh2(0xB3, 6.8, 78), 250000, amp=0.05, noise=0.01, seed=1)
    assert b and decode_burst(b[0])["model"] == "Fineoffset-WH2"
    # pure noise produces no burst
    rng = np.random.default_rng(1)
    chf = ChannelFilter(1024000, 0.0)
    det = BurstDetector(chf.fs_out)
    n = 0
    for _ in range(60):
        x = ((rng.standard_normal(51200) + 1j * rng.standard_normal(51200)) * 0.007).astype(np.complex64)
        n += len(det.process(chf.process(x)))
    assert n == 0


def test_constant_carrier_is_not_a_packet():
    fs = 250000
    t = np.arange(int(fs * 1.0))
    rng = np.random.default_rng(2)
    x = (0.03 * np.exp(2j * np.pi * 3000 * t / fs) + (rng.standard_normal(len(t)) + 1j * rng.standard_normal(len(t))) * 0.003).astype(np.complex64)
    det = BurstDetector(fs)
    det.process(((rng.standard_normal(20000) + 1j * rng.standard_normal(20000)) * 0.003).astype(np.complex64))
    out = []
    for i in range(0, len(x), 12500):
        out += det.process(x[i:i + 12500])
    out += det.process(np.zeros(12500, np.complex64))
    assert out == []


def test_chunk_independence():
    pairs = synth.hideki_ts04(7, 1, 12.6, 58) + [(600.0, 30000.0)] + synth.nexus(62, 1, 21.5, 46, repeats=3)
    results = []
    for chunk in (0.013, 0.05, 0.2):
        b = chain(pairs, 1024000, chunk=chunk, f_off=2000.0)
        results.append([(round(x.start_sample), len(x.train), (decode_burst(x) or {}).get("model")) for x in b])
    for r in results[1:]:
        assert [x[1:] for x in r] == [x[1:] for x in results[0]]                 # same pulse counts and decodes
        assert all(abs(a[0] - b[0]) <= 4 for a, b in zip(r, results[0]))         # starts within a few samples
    assert [m for _, _, m in results[0]] == ["Hideki-TS04", "Nexus-TH"]


def test_timing_accuracy():
    """Measured pulse widths of a clean burst are within a few microseconds of the nominal ones."""
    b = chain(synth.nexus(62, 1, 21.5, 46, repeats=2), 250000)[0]
    p = b.ook.pulses
    assert abs(np.median(p) - 500.0) < 12.0
    g = b.ook.gaps[:-1]
    cl = clusters(g)
    assert abs(cl[0]["center"] - 1000) < 15 and abs(cl[1]["center"] - 2000) < 15


# ------------------------------------------------------------------------------------------------ analyzer
def test_unknown_protocol_clustering():
    rng = np.random.default_rng(5)
    pairs = synth._unknown_pairs(rng)
    a = analyze(ook(pairs))
    assert a["modulation"] == "PPM"
    assert abs(a["short"] - 750) < 20 and abs(a["long"] - 1500) < 20
    assert len(a["rows"]) == 3 and all(r["n"] == 56 for r in a["rows"])
    assert a["rows"][0]["hex"] == a["rows"][1]["hex"] == a["rows"][2]["hex"]
    # PWM guess on a Fine Offset style frame, Manchester on an Oregon frame, PCM on WH25
    assert analyze(ook(synth.fineoffset_wh2(1, 5.0, 50)))["modulation"].startswith("PWM")
    assert analyze(ook(synth.oregon_thgr(0x5A, 2, 23.1, 52)))["modulation"] == "Manchester"
    pairs, _ = synth.fineoffset_wh25(0x1D, 22.6, 41, 1002.3)
    assert analyze(PulseTrain.from_pairs(pairs, fsk=True))["modulation"].startswith("PCM")


def test_try_all_and_inverted():
    tr = ook(synth.nexus(62, 1, 21.5, 46))
    from websdr.apps.ism.dsp import Burst
    b = Burst(ook=tr, fsk=None)
    assert [r["model"] for r in try_all(b)] == ["Nexus-TH"]
    inv = tr.inverted()
    assert len(inv) == len(tr) - 1
    assert decode_train(inv, "ook") is None


# ------------------------------------------------------------------------------------------------ demo
def test_demo_schedule_has_no_overlaps_and_is_deterministic():
    d = synth.IsmDemo()
    iv = d.intervals(125.0)
    assert len(iv) > 60
    for a, b in zip(iv, iv[1:]):
        assert a[1] + 0.05 <= b[0], (a, b)
    idx = np.arange(0, 250000, dtype=np.int64) + 250000 * 3
    x1 = d.render(433.92e6, 250000.0, idx)
    x2 = synth.IsmDemo().render(433.92e6, 250000.0, idx[:])
    assert x1 is not None and np.array_equal(x1, x2)
    # arbitrary chunk boundaries give the same samples
    a = d.render(433.92e6, 250000.0, idx[:1234])
    b = d.render(433.92e6, 250000.0, idx[1234:])
    both = np.concatenate([np.zeros(1234, np.complex64) if a is None else a, np.zeros(len(idx) - 1234, np.complex64) if b is None else b])
    assert np.allclose(both, x1, atol=1e-6)


def test_demo_through_device_every_sensor_decodes():
    dev = SyntheticDevice(realtime=False)
    demo = synth.IsmDemo()
    dev.extra_signals.append(lambda c, f, i: demo.render(c, f, i))
    dev.open(433.92e6, 1024000)
    chf = ChannelFilter(1024000, 0.0)
    det = BurstDetector(chf.fs_out)
    models, unknown = set(), 0
    for _ in range(31 * 10):
        for b in det.process(chf.process(dev.read(102400))):
            r = decode_burst(b)
            if r:
                models.add(r["model"])
            else:
                unknown += 1
    assert models >= {"Nexus-TH", "LaCrosse-TX", "Oregon-THGR228N", "Fineoffset-WH2", "Acurite-609TXC", "Hideki-TS04",
                      "Prologue-TH", "Fineoffset-WH25", "Generic-Remote"}
    assert unknown == 1


# ------------------------------------------------------------------------------------------------ app
async def _app_client(realtime=False):
    apps = []

    def factory():
        d = SyntheticDevice(realtime=realtime)
        for a in apps:
            a.demo_install(d)
        return d
    mgr = DeviceManager(factory)
    app = IsmApp(mgr)
    apps.append(app)
    sub = app.subapp()
    client = TestClient(TestServer(sub))
    await client.start_server()
    return app, client


def test_app_end_to_end():
    async def go():
        app, client = await _app_client(realtime=True)
        try:
            ws = await client.ws_connect("/ws")
            events, bursts, repeats, states, binary = [], [], [], [], 0
            t0 = time.time()
            asked = tried = False
            detail = None
            while time.time() - t0 < 32:
                m = await asyncio.wait_for(ws.receive(), 10)
                if m.type == WSMsgType.BINARY:
                    binary += 1
                    assert m.data[0] == ord("S")
                elif m.type == WSMsgType.TEXT:
                    d = json.loads(m.data)
                    {"event": events, "burst": bursts, "repeat": repeats, "state": states}.get(d["type"], []).append(d)
                    if d["type"] == "burst" and not asked:
                        asked = True
                        await ws.send_json({"type": "get_burst", "id": d["id"], "try": True})
                    if d["type"] == "burst_detail":
                        assert d["train"]["n"] == d["guess"]["n_pulses"] and d["trace"] and d["guess"]["rows"]
                        detail = d
                    if d["type"] == "try":
                        assert d["decoded"] == [] and d["guess"]["modulation"] == "PPM"
                        tried = True
                if tried and detail is not None and events:
                    break
            assert states and states[-1]["hardware"]["kind"] == "synthetic" and states[-1]["channel"]["fs_ch"] == 250000
            assert {e["model"] for e in events} >= {"Nexus-TH", "LaCrosse-TX", "Oregon-THGR228N"}
            assert repeats, "LaCrosse second frame should be merged as a repeat"
            assert bursts and bursts[0]["guess"]["modulation"] == "PPM"
            assert binary > 20
            # http
            r = await client.get("/api/devices.json")
            devs = await r.json()
            assert any(d["model"] == "Nexus-TH" and len(d["history"]) >= 1 for d in devs)
            r = await client.get("/api/events.json?format=csv")
            txt = await r.text()
            assert txt.startswith("time,model,id") and "Nexus-TH" in txt
            bid = events[-1]["burst_id"]
            r = await client.get(f"/api/bursts/{bid}.cu8")
            body = await r.read()
            assert r.status == 200 and len(body) > 1000 and len(body) % 2 == 0
            r = await client.get(f"/api/bursts/{bid}.ook")
            assert (await r.text()).startswith(";pulse data")
            r = await client.get(f"/api/bursts/{bid}.json")
            assert (await r.json())["train"]["n"] > 10
            # commands
            await ws.send_json({"type": "squelch", "db": 12})
            await ws.send_json({"type": "modulation", "mode": "ook"})
            await ws.send_json({"type": "freq", "freq_hz": 868.3e6})
            for _ in range(60):
                m = await asyncio.wait_for(ws.receive(), 10)
                if m.type == WSMsgType.TEXT and json.loads(m.data)["type"] == "state":
                    s = json.loads(m.data)
                    if s["channel"]["freq_hz"] == 868.3e6 and s["settings"]["mode"] == "ook":
                        break
            assert s["settings"]["squelch_db"] == 12 and s["hardware"]["center_hz"] == 868.3e6
            await ws.send_json({"type": "clear"})
            await ws.close()
        finally:
            await app.shutdown()
            await client.close()
    run(go())
