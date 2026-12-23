"""AIS: CRC, stuffing, published NMEA sentences, modem on synthetic IQ, tracker, demo traffic and the app over WebSocket."""
import asyncio
import json
import math

import numpy as np
import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.ais import modem, synth
from websdr.apps.ais.app import AisApp
from websdr.apps.ais.modem import AisReceiver, deframe, destuff, fcs, frame_bits, stuff
from websdr.apps.ais.parser import country, from_nmea, kind, nmea, parse, ship_type
from websdr.apps.ais.tracker import DEFAULT_AGE_S, MAX_TRAIL, Tracker, range_bearing
from websdr.device import DeviceManager, SyntheticDevice
from websdr.server import create_shell

FS = 1_024_000


# ------------------------------------------------------------------ bits

def test_crc_check_value_and_framing():
    # CRC-16/X-25 of "123456789" is 0x906E; here the bytes and the result are in transmission order (LSB first)
    rev = lambda v, n: int(f"{v:0{n}b}"[::-1], 2)
    assert rev(fcs(bytes(rev(c, 8) for c in b"123456789")), 16) == 0x906E
    assert stuff("0111111111110") == "011111011111010"
    rng = np.random.default_rng(1)
    for n in (72, 168, 424, 1008):
        for p in (0.5, 0.97):                                   # mostly ones: a lot of stuffing
            bits = "".join("1" if v else "0" for v in rng.random(n) < p)
            assert destuff(stuff(bits)) == bits and "111111" not in stuff(bits)
            air = frame_bits(bits)
            assert deframe(air[32:]) == (bits, True)
            k = 40 + int(rng.integers(n - 20))
            bad = air[:k] + "10"[int(air[k])] + air[k + 1:]
            assert deframe(bad[32:])[0] is None


# ------------------------------------------------------------------ messages

# Sentences that go round in the AIVDM literature (gpsd's AIVDM.txt and the test suites of the open source decoders)
VECTORS = [
    ("!AIVDM,1,1,,B,177KQJ5000G?tO`K>RA1wUbN0TKH,0*5C", dict(type=1, mmsi=477553000, status=5, status_text="Moored", turn=0.0, speed=0.0,
     lat=47.582833, lon=-122.345833, course=51.0, heading=181, second=15, country="Hong Kong", kind="ship")),
    ("!AIVDM,1,1,,A,13u?etPv2;0n:dDPwUM1U1Cb069D,0*24", dict(type=1, mmsi=265547250, turn=-2.9, speed=13.9, lat=57.660353, lon=11.832977,
     course=40.4, heading=41, second=53, country="Sweden")),
    ("!AIVDM,1,1,,A,403OviQuMGCqWrRO9>E6fE700@GO,0*4D", dict(type=4, mmsi=3669702, kind="base", utc="2007-05-14T19:57:39Z", lat=36.883767,
     lon=-76.352362, epfd="Surveyed", country="United States")),
    ("!AIVDM,2,1,1,A,55?MbV02;H;s<HtKR20EHE:0@T4@Dn2222222216L961O5Gf0NSQEp6ClRp8,0*1C !AIVDM,2,2,1,A,88888888880,2*25",
     dict(type=5, mmsi=351759000, imo=9134270, callsign="3FOF8", name="EVER DIADEM", ship_type=70, ship_type_text="Cargo", dim=[225, 70, 1, 31],
          length=295, beam=32, eta="05-15 14:00", draught=12.2, destination="NEW YORK", epfd="GPS")),
    ("!AIVDM,1,1,,B,91b55wi;hbOS@OdQAC062Ch2089h,0*30", dict(type=9, mmsi=111232511, kind="aircraft", altitude=303, speed=42, lat=58.144,
     lon=-6.278843, course=154.5, second=15, country="United Kingdom")),
    ("!AIVDM,1,1,,B,;4R33:1uUK2F`q?mOt@@GoQ00000,0*5D", dict(type=11, mmsi=304137000, utc="2009-05-22T02:22:40Z", lat=28.409117, lon=-94.407683)),
    ("!AIVDM,1,1,,A,>5?Per18=HB1U:1@E=B0m<L,2*51", dict(type=14, mmsi=351809000, text="RCVD YR TEST MSG")),
    ("!AIVDM,1,1,,A,B52K>;h00Fc>jpUlNV@ikwpUoP06,0*4C", dict(type=18, mmsi=338087471, speed=0.1, lat=40.68454, lon=-74.072132, course=79.6,
     heading=None, second=49)),
    ("!AIVDM,1,1,,B,C5N3SRgPEnJGEBT>NhWAwwo862PaLELTBJ:V00000000S0D:R220,0*0B", dict(type=19, mmsi=367059850, name="CAPT.J.RIMES",
     ship_type=70, dim=[5, 21, 4, 4], speed=8.7, lat=29.543695, lon=-88.810392, course=335.9, heading=None)),
    ("!AIVDM,2,1,7,B,E4eHJhPR37q0000000000000000KUOSc=rq4h00000a,0*4A !AIVDM,2,2,7,B,@20,4*54", dict(type=21, mmsi=316021442, aid_type=1,
     name="DFO2", lat=48.65457, lon=-123.429155, off_position=True, virtual=False, epfd="GPS")),
    ("!AIVDM,1,1,,A,H42O55i18tMET00000000000000,2*6D", dict(type=24, part="A", mmsi=271041815, name="PROGUY", country="Turkey")),
    ("!AIVDM,1,1,,A,H52KMeDU653hhhi0000000000000,0*1A", dict(type=24, part="B", mmsi=338091445, ship_type=37, vendor="FEC", callsign=None)),
    ("!AIVDO,1,1,,A,H8=;nnT000000000000000Wg8Jb0,0*26", dict(type=24, part="B", dim=[317, 456, 26, 42])),
    ("!AIVDO,1,1,,A,H>W@vFTe6??406t2??21J0Wg8Jb0,0*6F", dict(type=24, part="B", kind="craft", callsign="BOOBAZ", mothership=666666666)),
    ("!AIVDM,1,1,,B,KC5E2b@U19PFdLbMuc5=ROv62<7m,0*16", dict(type=27, mmsi=206914217, status=2, lat=4.84, lon=137.023333, speed=57, course=167)),
]


@pytest.mark.parametrize("text,want", VECTORS, ids=[f"{i}-type{w['type']}" for i, (_, w) in enumerate(VECTORS)])
def test_published_sentences(text, want):
    bits = from_nmea(text.split())
    got = parse(bits)
    assert {k: got[k] for k in want} == want
    if text.startswith("!AIVDM,1,"):                            # and back to the same sentence
        assert nmea(bits, text.split(",")[4]) == [text]


def test_nmea_multipart_and_errors():
    s = VECTORS[3][0].split()
    assert nmea(from_nmea(s), "A", 1) == s
    long = nmea("10" * 504, "B", 13)
    assert len(long) == 3 and all(len(x) + 2 <= 82 for x in long) and long[0].startswith("!AIVDM,3,1,3,B,") and from_nmea(long) == "10" * 504
    with pytest.raises(ValueError):
        from_nmea(["!AIVDM,1,1,,B,177KQJ5000G?tO`K>RA1wUbN0TKH,0*5D"])


def test_not_available_values_signs_and_scaling():
    m = parse(synth.msg_position(224000001, None, None))
    assert all(m[k] is None for k in ("lat", "lon", "speed", "course", "heading", "turn", "second", "status_text"))
    m = parse(synth.msg_position(224000001, -33.5, -70.25, 102.2, 359.9, 359, 0, 127, 59, msg=3))
    assert (m["lat"], m["lon"], m["speed"], m["course"], m["heading"], m["turn"]) == (-33.5, -70.25, 102.2, 359.9, 359, 10.0)
    assert parse(synth.msg_position(1, 0, 0, turn=-127))["turn"] == -10.0
    m = parse(synth.msg_long_range(224000001, None, None, 63, 511))
    assert m["lat"] is m["lon"] is m["speed"] is m["course"] is None and m["coarse"]
    m = parse(synth.msg_long_range(224000001, -12.345, -179.99, 20, 359))
    assert (m["lat"], m["lon"], m["speed"], m["course"]) == (-12.345, -179.99, 20, 359)
    m = parse(synth.msg_static(224000001, "", eta=(0, 0, 24, 60)))
    assert all(m[k] is None for k in ("name", "callsign", "imo", "eta", "draught", "destination", "length", "ship_type_text"))
    m = parse(synth.msg_aircraft(111224000, 1, 2, 4095, 1023, None))
    assert m["altitude"] is None and m["speed"] is None and m["course"] is None
    assert parse(synth.msg_base(2240000, 1, 2))["utc"] is None
    m = parse(synth.msg_aid(992240001, 36, -5, "A NAME LONGER THAN TWENTY", 30, virtual=True))
    assert m["name"] == "A NAME LONGER THAN TWENTY" and m["virtual"]
    assert parse(synth.msg_safety(970000001, "SART TEST"))["text"] == "SART TEST"
    assert parse("0" * 168) is None and parse(synth.msg_position(1, 0, 0)[:160]) is None and parse("1" * 20) is None
    for n in range(38, 430):                                    # nothing of any type and length may raise
        for t in range(64):
            parse((f"{t:06b}" + "0110100101" * 43)[:n])


def test_mmsi_kinds_countries_and_ship_types():
    for mmsi, k, c in ((224123456, "ship", "Spain"), (2241234, "base", "Spain"), (992351234, "aton", "United Kingdom"),
                       (111232500, "aircraft", "United Kingdom"), (970123456, "sart", None), (972123456, "mob", None), (974123456, "epirb", None),
                       (982240001, "craft", "Spain"), (823212345, "handheld", "United Kingdom"), (23212345, "group", "United Kingdom")):
        assert (kind(mmsi), country(mmsi)) == (k, c), mmsi
    assert [ship_type(c) for c in (0, 30, 52, 60, 71, 89, 99, 38)] == \
        [None, "Fishing", "Tug", "Passenger", "Cargo, hazardous A", "Tanker", "Other", "Type 38"]


# ------------------------------------------------------------------ modem

def make_iq(msgs, eb_n0_db, fs=FS, center=162.0e6, seed=0, gap=0.04, h=1.0):
    """[(bits, channel, frequency error Hz)] -> IQ with one burst every ``gap`` s at random sub-sample times."""
    rng = np.random.default_rng(seed)
    n = int((len(msgs) * gap + 0.25) * fs)
    x = np.zeros(n, np.complex64)
    for i, (bits, ch, off) in enumerate(msgs):
        t0 = i * gap + 0.002 + rng.random() * 0.002
        k = np.arange(int(t0 * fs), min(n, int((t0 + gap) * fs)))
        f = modem.CHANNELS[ch] - center + off
        x[k] += 0.1 * synth.burst(bits, k / fs - t0, first=1 - 2 * (i // 2 % 2)) * np.exp(1j * (2 * np.pi * f * k / fs + rng.random() * 6))
    if eb_n0_db is not None:
        sigma = 0.1 * math.sqrt(fs / modem.BAUD / 10 ** (eb_n0_db / 10) / 2)
        x += sigma * (rng.standard_normal(n, np.float32) + 1j * rng.standard_normal(n, np.float32))
    return x


def random_msgs(n, off=0.0, seed=0):
    rng = np.random.default_rng(seed)
    return [("".join(rng.choice(["0", "1"], 168)), "AB"[i % 2], off) for i in range(n)]


@pytest.mark.parametrize("eb,off,need", [(30, 0, 40), (14, 2500, 39), (12, -1500, 39), (10, 1500, 38), (8, 0, 33), (7, -1500, 26)])
def test_iq_to_messages_at_several_snr_and_offsets(eb, off, need):
    msgs = random_msgs(40, off, eb)
    rx = AisReceiver(162e6, FS)
    got = rx.process(make_iq(msgs, eb, seed=eb))
    assert {g["bits"] for g in got} <= {m[0] for m in msgs} and len(got) >= need, len(got)
    assert abs(np.median([g["freq_hz"] for g in got]) - off) < 15
    if eb == 30:
        assert [(g["ch"], g["bits"]) for g in sorted(got, key=lambda g: g["at"])] == [(c, b) for b, c, _ in msgs]
        assert rx.bad_crc == 0 and all(abs(g["level_db"] + 20) < 0.5 for g in got)


def test_result_does_not_depend_on_block_sizes():
    x = make_iq(random_msgs(12, 700, 3), 9, seed=3)
    ref = AisReceiver(162e6, FS).process(x)
    assert len(ref) >= 10
    rng = np.random.default_rng(4)
    for sizes in ([102400], [1000], [65536, 7, 40001], rng.integers(1, 90000, 400).tolist()):
        rx, got, i, k = AisReceiver(162e6, FS), [], 0, 0
        while i < len(x):
            n = sizes[k % len(sizes)]
            got += rx.process(x[i:i + n])
            i, k = i + n, k + 1
        assert got == ref


@pytest.mark.parametrize("fs,center", [(2_400_000, 162.0e6), (1_024_000, 161.7e6), (1_920_000, 162.3e6), (2_048_000, 162.0e6), (250_000, 162.0e6)])
def test_other_sample_rates_and_centres(fs, center):
    msgs = random_msgs(8, 300, 5)
    got = AisReceiver(center, fs).process(make_iq(msgs, 14, fs, center, 5))
    assert {g["bits"] for g in got} == {m[0] for m in msgs}


def test_out_of_span():
    rx = AisReceiver(163e6, FS)
    assert rx.out_of_span and rx.process(np.zeros(FS, np.complex64)) == []


def test_two_channels_at_the_same_time_and_long_messages():
    rng = np.random.default_rng(6)
    msgs = [("".join(rng.choice(["0", "1"], n)), "A", 0.0) for n in (72, 96, 312, 424, 1008, 168)]
    other = [(b[::-1], "B", 900.0) for b, _, _ in msgs]
    got = AisReceiver(162e6, FS).process(make_iq(msgs, 28, seed=6, gap=0.15) + 0.2 * make_iq(other, None, seed=7, gap=0.15))
    assert {g["bits"] for g in got if g["ch"] == "A"} == {m[0] for m in msgs}
    assert {g["bits"] for g in got if g["ch"] == "B"} == {m[0] for m in other}             # 14 dB weaker


@pytest.mark.parametrize("name", ["index", "drift", "noise"])
def test_imperfect_transmitters(name):
    """Modulation index 10 % low, 300 Hz of drift in a burst, phase noise: 48 kS/s channel at Eb/N0 = 18 dB."""
    rng = np.random.default_rng(8)
    ok = 0
    for bits, _, _ in random_msgs(20, seed=8):
        ph = modem.gmsk_phase(modem.nrzi_levels(frame_bits(bits) + "00"))
        n = np.arange(len(ph))
        if name == "index":
            ph = ph * 0.9
        elif name == "drift":
            ph = ph + np.pi * 300 * n ** 2 / modem.RATE / len(ph)
        else:
            ph = ph + np.cumsum(rng.standard_normal(len(ph))) * 0.05
        x = np.concatenate((np.zeros(900), np.exp(1j * ph), np.zeros(8000)))
        x = x + math.sqrt(modem.SPS / 10 ** 1.8 / 2) * (rng.standard_normal(len(x)) + 1j * rng.standard_normal(len(x)))
        ok += [m["bits"] for m in modem.ChannelDecoder().process(x.astype(np.complex64))] == [bits]
    assert ok >= 19


def test_noise_and_foreign_signals_give_no_messages():
    rng = np.random.default_rng(9)
    rx = AisReceiver(162e6, FS)
    t = np.arange(FS) / FS
    for i in range(20):
        x = 0.05 * (rng.standard_normal(FS, np.float32) + 1j * rng.standard_normal(FS, np.float32))
        if i % 4 == 1:                                          # NFM voice-like carrier on channel A, plain carrier on B
            x = x + np.exp(1j * (2 * np.pi * -25e3 * t + 3 * np.sin(2 * np.pi * 700 * t))) + np.exp(2j * np.pi * 25.3e3 * t)
        assert rx.process(x.astype(np.complex64)) == []
    assert AisReceiver(162e6, FS).process(np.zeros(FS, np.complex64)) == []


# ------------------------------------------------------------------ tracker

def test_tracker_merges_ages_and_measures():
    t = Tracker()
    t.set_home((36.0, -5.0))
    t.update(parse(synth.msg_position(224000001, 36.0, -5.5, 10, 90, 91, 0)), 100.0, ch="A")
    t.update(parse(synth.msg_static(224000001, "NAME", "CALL", 9, 70, (10, 20, 3, 4), dest="PORT")), 101.0, ch="B")
    v = t.vessels[224000001]
    assert (v["name"], v["destination"], v["speed"], v["class"], v["messages"], v["ch"], v["seen"]) == ("NAME", "PORT", 10, "A", 2, "B", 101.0)
    assert abs(v["distance_km"] - 44.98) < 0.1 and abs(v["bearing"] - 270) < 0.5 and t.max_range_km == v["distance_km"]
    t.update(parse(synth.msg_long_range(224000001, 36.1, -5.6, 12, 95)), 110.0)             # coarse: ignored while a fine one is fresh
    assert v["lon"] == -5.5 and v["speed"] == 10 and v["messages"] == 3
    t.update(parse(synth.msg_long_range(224000001, 36.1, -5.6, 12, 95)), 400.0)
    assert v["lon"] == -5.6 and v["coarse"] and len(v["trail"]) == 1
    t.update(parse(synth.msg_position(224000001, None, None)), 401.0)                       # keeps the last position, not the speed
    assert v["lon"] == -5.6 and v["speed"] is None and v["name"] == "NAME"
    for i in range(300):
        t.update(parse(synth.msg_position_b(224000002, 36 + i * 0.001, -5)), 500.0 + i)
    b = t.vessels[224000002]
    assert b["class"] == "B" and len(b["trail"]) == MAX_TRAIL
    ch, gone = t.take_changes()
    assert {x["mmsi"] for x in ch} == {224000001, 224000002} and gone == [] and "trail" not in ch[0] and t.take_changes() == ([], [])
    t.expire(402.0 + DEFAULT_AGE_S)
    assert set(t.vessels) == {224000002} and t.take_changes() == ([], [224000001])
    d, brg = range_bearing(0, 179.5, 0, -179.5)
    assert abs(d - 111.2) < 0.1 and abs(brg - 90) < 1e-6


def test_tracker_is_bounded(monkeypatch):
    monkeypatch.setattr("websdr.apps.ais.tracker.MAX_VESSELS", 50)
    t = Tracker()
    for i in range(200):
        t.update(parse(synth.msg_position(224000000 + i, 1, 1)), float(i))
        t.update(parse(synth.msg_position(970000000 + i, 1, 1, status=14)), float(i))
    assert len(t.vessels) == 50 and len(t.alerts) <= 100 and 970000199 in t.alerts


def test_alerts():
    t = Tracker()
    a = t.update(parse(synth.msg_position(970000001, 36, -5, status=14)), 1.0)
    assert a["kind"] == "sart" and a["active"] is True and t.update(parse(synth.msg_position(970000001, 36, -5, status=14)), 2.0) is None
    a = t.update(parse(synth.msg_safety(972000002, "MOB TEST")), 3.0)
    assert a["active"] is False and a["lat"] is None
    assert t.update(parse(synth.msg_safety(972000002, "MOB ACTIVE")), 4.0)["active"] is True
    assert t.update(parse(synth.msg_position(974000003, None, None, status=0)), 5.0)["active"] is None
    assert t.update(parse(synth.msg_position(224000001, 36, -5)), 5.0) is None and len(t.alerts) == 3
    t.expire(2000.0)
    assert not t.alerts


# ------------------------------------------------------------------ demo and app

def test_demo_is_a_pure_function_of_the_index_and_decodes():
    d = synth.AisDemo()
    idx = np.arange(0, FS * 4)
    x = d.render(162e6, FS, idx)
    for a, b in ((0, 5000), (400000, 460001), (FS, 2 * FS)):
        part = d.render(162e6, FS, idx[a:b])
        assert np.array_equal(x[a:b], np.zeros(b - a, np.complex64) if part is None else part)
    assert d.render(161e6, FS, idx[:FS]) is None and d.render(100e6, 2_400_000, idx[:FS]) is None
    got = [parse(m["bits"]) for m in AisReceiver(162e6, FS).process(x)]
    assert {1, 4, 5} <= {m["type"] for m in got} and "DEMO ESTRECHO" in {m.get("name") for m in got}
    y = d.render(162.3e6, 2_400_000, np.arange(0, 4_800_000))
    assert len(AisReceiver(162.3e6, 2_400_000).process(y)) >= 6


def test_app_over_websocket():
    async def go():
        app = AisApp(None)

        def make():
            d = SyntheticDevice(realtime=False)
            app.demo_install(d)
            return d
        app.manager = manager = DeviceManager(make)
        c = TestClient(TestServer(create_shell([app], manager)))
        await c.start_server()
        try:
            ws = await c.ws_connect("/ais/ws")

            async def until(pred):
                while True:
                    m = await ws.receive(timeout=20)
                    v = json.loads(m.data) if m.type == WSMsgType.TEXT else {"type": "S", "n": len(m.data)}
                    if pred(v):
                        return v
            s = await until(lambda v: v["type"] == "state")
            assert s["home"] is None and s["stats"]["messages"] == 0
            assert (await until(lambda v: v["type"] == "vessels"))["full"]
            assert (await until(lambda v: v["type"] == "S"))["n"] == 15 + 1024
            m = await until(lambda v: v["type"] == "message" and v["msg"] == 5)
            assert len(m["nmea"]) == 2 and parse(from_nmea(m["nmea"]))["name"] == m["name"]
            a = await until(lambda v: v["type"] == "alert")
            assert a["kind"] == "mob" and a["active"] is False
            await ws.send_json({"type": "home", "lat": 36.1, "lon": -5.4})
            s = await until(lambda v: v["type"] == "state" and v["home"] == [36.1, -5.4])
            assert s["running"] and s["demo"] and not s["out_of_span"] and s["alerts"][0]["mmsi"] == 972990012
            v = await until(lambda v: v["type"] == "vessels" and any(x["distance_km"] for x in v["vessels"]))
            assert not v["full"] and "trail" not in v["vessels"][0]
            for bad in ({"type": "home", "lat": 95, "lon": 0}, {"type": "home", "lat": "x", "lon": 0}, {"type": "nonsense"}):
                await ws.send_json(bad)
                await until(lambda v: v["type"] == "error")
            j = await (await c.get("/ais/api/vessels")).json()
            assert len(j["vessels"]) >= 8 and all("trail" in v for v in j["vessels"])
            r = await c.get("/ais/api/vessels.csv")
            rows = (await r.text()).splitlines()
            assert r.content_type == "text/csv" and rows[0].startswith("mmsi,kind") and any("DEMO ATLANTIC" in x for x in rows)
            lines = (await (await c.get("/ais/api/nmea")).text()).splitlines()
            assert len(lines) > 10 and all(x.startswith("!AIVDM,") for x in lines)
            assert "ais.js" in await (await c.get("/ais/")).text() and (await c.get("/ais/static/ais.js")).status == 200
            await ws.send_json({"type": "hardware", "center_hz": 150e6})
            await until(lambda v: v["type"] == "state" and v["out_of_span"])
            await ws.send_json({"type": "clear"})
            await until(lambda v: v["type"] == "cleared")
            s = await until(lambda v: v["type"] == "state" and v["stats"]["messages"] == 0)
            assert s["stats"]["vessels"] == 0 and s["stats"]["bad_crc"] == 0
        finally:
            await app.shutdown()
            await c.close()
        assert not app.status()["running"]
    asyncio.run(asyncio.wait_for(go(), 50))


def test_text_from_the_air_is_not_a_spreadsheet_formula():
    from websdr.apps.ais.app import _cell
    assert _cell("=1+1") == "'=1+1" and _cell("@A") == "'@A" and _cell("NAME") == "NAME" and _cell(-5.5) == -5.5
