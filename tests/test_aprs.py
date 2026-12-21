"""APRS app: HDLC/AX.25, AFSK modem, APRS parsing, chain with the synthetic device, websocket end to end."""
import asyncio
import json
import struct

import numpy as np
import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.aprs import afsk, ax25
from websdr.apps.aprs import synth as S
from websdr.apps.aprs.app import AprsApp
from websdr.apps.aprs.chain import AprsChain
from websdr.apps.aprs.parser import distance_bearing, parse_aprs, symbol_name
from websdr.device import DeviceManager, SyntheticDevice


def P(dst, info, src="N0CALL"):
    return parse_aprs({"src": src, "dst": dst, "path": [], "info": info.encode("latin-1")})


# ------------------------------------------------------------------ HDLC / AX.25

def test_crc16_x25_check_value():
    assert ax25.crc16(b"123456789") == 0x906E


def test_hdlc_roundtrip_with_stuffing_and_flags():
    frame = ax25.encode_frame("EA4XYZ-9", "APRS", ["WIDE1-1*"], bytes([0xFF, 0x7E, 0x1F, 0x3F, 0xFF, 0xFF, 0x00]) + b"x" * 20)
    bits = ax25.hdlc_bits(frame, 4, 3)
    # no run of more than five ones between the flags
    body = "".join(map(str, bits))[8 * 4:-8 * 3]
    assert "111111" not in body
    dec = ax25.HdlcDecoder()
    assert dec.feed(bits) == [frame]
    dec2 = ax25.HdlcDecoder()
    got = []
    for i in range(0, len(bits), 7):                    # arbitrary chunking
        got += dec2.feed(bits[i:i + 7])
    assert got == [frame]


def test_hdlc_rejects_bad_fcs_and_abort():
    frame = ax25.encode_frame("EA4XYZ", "APRS", [], b"hello world, this is a test")
    bits = ax25.hdlc_bits(frame, 3, 2)
    bad = list(bits)
    bad[8 * 3 + 40] ^= 1                                # flip a data bit
    dec = ax25.HdlcDecoder()
    assert dec.feed(bad) == [] and dec.bad_fcs == 1
    aborted = bits[:8 * 3 + 100] + [1] * 8 + [0] + bits[8 * 3 + 100:]     # 8 ones in a row = abort
    assert ax25.HdlcDecoder().feed(aborted) == []


def test_ax25_encode_parse_and_tnc2():
    fr = ax25.encode_frame("EA4XYZ-9", "APRS", ["WIDE1-1*", "WIDE2-2"], "!4025.00N/00341.00W>Hi")
    d = ax25.parse_frame(fr)
    assert (d["src"], d["dst"], d["pid"], d["ui"]) == ("EA4XYZ-9", "APRS", 0xF0, True)
    assert d["path"] == [{"call": "WIDE1-1", "h": True}, {"call": "WIDE2-2", "h": False}]
    assert ax25.tnc2(d) == "EA4XYZ-9>APRS,WIDE1-1*,WIDE2-2:!4025.00N/00341.00W>Hi"
    assert ax25.parse_frame(b"\x00" * 20) is None
    with pytest.raises(ValueError):
        ax25.encode_frame("TOOLONGCALL", "APRS")


# ------------------------------------------------------------------ AFSK modem

def _frame(i=0):
    return ax25.encode_frame("EA4XYZ-9", "APRS", ["WIDE1-1*", "WIDE2-1"],
                             S.info_position(40.4 + i * 1e-3, -3.7, "/", ">", f"test {i}", course=90, speed_kn=20, messaging=True))


def _decode(audio, fs=48000, **kw):
    return AfskDemodulator_frames(afsk.AfskDemodulator(fs, **kw), audio)


def AfskDemodulator_frames(d, audio, chunk=None):
    out = []
    if chunk is None:
        out += d.process(audio)
    else:
        for i in range(0, len(audio), chunk):
            out += d.process(audio[i:i + chunk])
    return [x["frame"] for x in out]


def test_afsk_roundtrip_clean_and_chunking_independent():
    fr = _frame()
    a = afsk.afsk_modulate(ax25.hdlc_bits(fr, 10), amp=0.5, lead_s=0.1, tail_s=0.1)
    assert _decode(a) == [fr]
    for chunk in (1, 97, 960, 5000):
        d = afsk.AfskDemodulator()
        sig = a[:4800] if chunk == 1 else a              # 1-sample chunks on a short prefix only (speed): nothing may crash
        res = AfskDemodulator_frames(d, sig, chunk)
        assert res == ([] if chunk == 1 else [fr]), chunk


def test_afsk_noise_decode_rate():
    """At 5 dB audio SNR (signal power / white noise power over the full 24 kHz) every frame decodes; ~ -1 dB still >80 %."""
    rng = np.random.default_rng(3)
    for sigma, need in ((0.2, 1.0), (0.4, 0.8)):          # 4.9 dB, -1.1 dB
        ok = 0
        for i in range(30):
            fr = _frame(i)
            a = afsk.afsk_modulate(ax25.hdlc_bits(fr, 10), amp=0.5, lead_s=0.1, tail_s=0.1)
            a = a + rng.normal(0, sigma, len(a)).astype(np.float32)
            ok += fr in _decode(a)
        assert ok / 30 >= need, (sigma, ok)


def test_afsk_clock_drift_and_tone_scale():
    fr = _frame()
    for ppm in (-2000, 2000):
        a = afsk.afsk_modulate(ax25.hdlc_bits(fr, 10), amp=0.5, baud_ppm=ppm, lead_s=0.1, tail_s=0.1)
        assert _decode(a) == [fr], ppm
    for scale in (0.96, 1.03):                           # whole modem off-frequency (sound card clock, radio deviation)
        a = afsk.afsk_modulate(ax25.hdlc_bits(fr, 10), amp=0.5, baud_ppm=(scale - 1) * 1e6, mark=1200 * scale,
                               space=2200 * scale, lead_s=0.1, tail_s=0.1)
        assert fr in _decode(a), scale


def test_afsk_other_sample_rate_and_back_to_back_frames():
    fs = 22050
    f1, f2 = _frame(1), _frame(2)
    bits = ax25.hdlc_bits(f1, 8, 1) + ax25.hdlc_bits(f2, 1, 2)            # shared flag between frames
    a = afsk.afsk_modulate(bits, fs, amp=0.4, lead_s=0.05, tail_s=0.05)
    assert _decode(a, fs) == [f1, f2]


def test_afsk_demodulator_ignores_noise_and_voice_like_audio():
    rng = np.random.default_rng(5)
    a = rng.normal(0, 0.3, 48000 * 20).astype(np.float32)
    d = afsk.AfskDemodulator()
    assert AfskDemodulator_frames(d, a, 4800) == []


# ------------------------------------------------------------------ APRS parsing (APRS 1.0.1 examples)

def test_parse_plain_position_symbol_course_altitude_phg():
    p = P("APRS", "!4903.50N/07201.75W>088/036/A=001234PHG2360 Test")
    assert p["type"] == "position" and p["messaging"] is False
    assert p["lat"] == pytest.approx(49.058333, abs=1e-5) and p["lon"] == pytest.approx(-72.029167, abs=1e-5)
    assert (p["symbol"], p["symbol_name"]) == ("/>", "Car")
    assert p["course"] == 88 and p["speed_kmh"] == pytest.approx(36 * 1.852, abs=0.1)
    assert p["altitude_m"] == pytest.approx(1234 * 0.3048, abs=0.1)
    q = P("APRS", "=4903.50N/07201.75W#PHG5132Digi")
    assert q["messaging"] and q["phg"] == {"power_w": 25, "height_m": 6.1, "gain_dbi": 3, "directivity_deg": 90}
    assert q["comment"] == "Digi"


def test_parse_position_ambiguity_and_timestamp():
    assert P("APRS", "!4903.5 N/07201.7 W>")["ambiguity"] == 1
    p = P("APRS", "!4903.  N/07201.  W>")
    assert p["ambiguity"] == 2
    assert abs(p["lat"] - 49.058333) < 0.01
    t = P("APRS", "/092345z4903.50N/07201.75W>Hello")
    assert t["timestamp"] == "092345z" and t["messaging"] is False and t["comment"] == "Hello"
    assert P("APRS", "@092345/4903.50N/07201.75W>")["timestamp"] == "092345/"


def test_parse_compressed_spec_example():
    p = P("APRS", "=/5L!!<*e7>7P[")
    assert p["compressed"] and p["lat"] == pytest.approx(49.5, abs=1e-4) and p["lon"] == pytest.approx(-72.75, abs=1e-4)
    assert (p["symbol"], p["course"]) == ("/>", 88)
    assert p["speed_kmh"] == pytest.approx(36.2 * 1.852, abs=0.2)


def test_compressed_encode_parse_roundtrip():
    info = S.info_compressed(40.52, -3.88, "/", "k", "txt", course=252, speed_kn=36)
    p = P("APRS", info)
    assert p["lat"] == pytest.approx(40.52, abs=1e-4) and p["lon"] == pytest.approx(-3.88, abs=1e-4)
    assert p["course"] == 252 and p["comment"] == "txt" and p["symbol_name"] == "Truck"


def test_parse_mice_spec_example():
    # APRS101 chapter 10: destination S32U6T-style example, 33 25.64 N 112 07.74 W, 20 kn, 251 deg
    p = P("S32UVT", "`(_fn\"Oj/")
    assert p["type"] == "mic-e"
    assert p["lat"] == pytest.approx(33 + 25.64 / 60, abs=1e-6) and p["lon"] == pytest.approx(-(112 + 7.74 / 60), abs=1e-6)
    assert p["speed_kmh"] == pytest.approx(20 * 1.852, abs=0.1) and p["course"] == 251
    assert (p["symbol"], p["symbol_name"]) == ("/j", "Jeep")


def test_mice_encode_decode_many_positions():
    rng = np.random.default_rng(7)
    for _ in range(200):
        lat, lon = rng.uniform(-80, 80), rng.uniform(-179, 179)
        sp, co, msg = int(rng.integers(0, 150)), int(rng.integers(1, 359)), int(rng.integers(0, 8))
        dst, info = S.mice(lat, lon, sp, co, "/", ">", msg=msg, alt_m=123)
        p = P(dst, info)
        assert p["lat"] == pytest.approx(lat, abs=1.0 / 6000 + 1e-9), (lat, lon, dst, info)
        assert p["lon"] == pytest.approx(lon, abs=1.0 / 6000 + 1e-9)
        assert p["speed_kmh"] == pytest.approx(sp * 1.852, abs=0.1) and p["course"] == co
        assert p["altitude_m"] == 123
        assert p["mice_message"] == ["Emergency", "Priority", "Special", "Committed", "Returning", "In Service", "En Route", "Off Duty"][msg]


def test_parse_weather_positionless_and_with_position():
    w = P("APRS", "_10090000c220s004g005t077r000p000P000h50b09900wRSW")["weather"]
    assert w["wind_dir"] == 220 and w["wind_speed_kmh"] == pytest.approx(4 * 1.609, abs=0.05)
    assert w["gust_kmh"] == pytest.approx(5 * 1.609, abs=0.05) and w["temp_c"] == 25.0
    assert w["humidity"] == 50 and w["pressure_hpa"] == 990.0 and w["rain_1h_mm"] == 0.0
    p = P("APRS", "@092345z4903.50N/07201.75W_220/004g005t-05r010p020P030h00b10132")
    assert p["type"] == "weather" and p["symbol_name"] == "Weather station"
    assert p["weather"]["temp_c"] == pytest.approx(-20.6, abs=0.1) and p["weather"]["humidity"] == 100
    assert p["weather"]["rain_1h_mm"] == pytest.approx(2.5, abs=0.05) and p["weather"]["pressure_hpa"] == pytest.approx(1013.2)


def test_parse_message_ack_object_item_status_telemetry_nmea():
    m = P("APRS", ":EA4XYZ-9 :Hello there{123")["message"]
    assert (m["to"], m["text"], m["id"], m["kind"]) == ("EA4XYZ-9", "Hello there", "123", "message")
    assert P("APRS", ":EA4XYZ-9 :ack123")["message"] == {"to": "EA4XYZ-9", "kind": "ack", "id": "123"}
    assert P("APRS", ":EA4XYZ-9 :rej7")["message"]["kind"] == "rej"
    assert P("APRS", ":BLN1     :Net tonight")["message"]["kind"] == "bulletin"
    o = P("APRS", ";LEADER   *092345z4903.50N/07201.75W>088/036")
    assert o["type"] == "object" and o["object"] == {"name": "LEADER", "live": True} and o["course"] == 88
    assert P("APRS", ";LEADER   _092345z4903.50N/07201.75W>")["object"]["live"] is False
    i = P("APRS", ")AID #2!4903.50N/07201.75WA")
    assert i["type"] == "item" and i["object"]["name"] == "AID #2" and i["symbol"] == "/A"
    assert P("APRS", ">Net control")["comment"] == "Net control"
    t = P("APRS", "T#005,199,000,255,073,123,01101001")["telemetry"]
    assert t["analog"] == [199, 0, 255, 73, 123] and t["digital"] == "01101001"
    n = P("APRS", "$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A")
    assert n["type"] == "nmea" and n["lat"] == pytest.approx(48.1173) and n["course"] == 84
    assert P("APRS", "garbage")["type"] == "unknown"


def test_dao_symbols_and_distance():
    p = P("APRS", "!4903.50N/07201.75W>comment !w5L!")
    assert p["lat"] > 49.058333 and p["comment"] == "comment"
    assert symbol_name("/", "#") == "Digipeater" and symbol_name("\\", "&") == "Gateway" and symbol_name("/", "_") == "Weather station"
    d, b = distance_bearing(40.4168, -3.7038, 41.3851, 2.1734)             # Madrid - Barcelona
    assert d == pytest.approx(505, abs=5) and b == pytest.approx(75.8, abs=1)


def test_encoders_parse_back():
    p = P("APRS", S.info_position(40.4168, -3.7038, "\\", "#", "hi", course=10, speed_kn=5, alt_ft=2100))
    assert p["lat"] == pytest.approx(40.4168, abs=1e-4) and p["symbol"] == "\\#" and p["altitude_m"] == pytest.approx(640.1, abs=0.1)
    w = P("APRS", S.info_weather(40.5, -3.66, wind_dir=220, wind_mph=4, gust_mph=9, temp_f=77, humidity=48, baro_dpa=10135))
    assert w["weather"]["pressure_hpa"] == 1013.5 and w["weather"]["humidity"] == 48
    assert P("APRS", S.info_message("EB1ABC-7", "hola", "12"))["message"]["id"] == "12"


# ------------------------------------------------------------------ chain with the synthetic device

def _demo_device():
    dev = SyntheticDevice(realtime=False)
    demo = S.AprsDemo()
    dev.extra_signals.append(lambda c, f, i: demo.render(c, f, i))
    return dev, demo


def test_demo_render_is_chunk_independent():
    demo = S.AprsDemo()
    fs = 1024000
    c = 144.8e6 + 0.25 * fs
    idx = np.arange(int(2.5 * fs), int(2.5 * fs) + 20000)
    whole = demo.render(c, fs, idx)
    parts = np.concatenate([demo.render(c, fs, idx[i:i + 777]) for i in range(0, len(idx), 777)])
    assert np.allclose(whole, parts, atol=1e-6)
    assert demo.render(100e6, fs, idx) is None                           # channel outside the captured span


def _run_chain(fs, seconds, offset_hz=0.0):
    dev, demo = _demo_device()
    center = 144.8e6 + 0.25 * fs + offset_hz
    dev.open(center, fs)
    chain = AprsChain(fs, 144.8e6 - center)
    got = []
    for _ in range(int(seconds * 10)):
        _, fr = chain.process(dev.read(fs // 10))
        got += [f["frame"] for f in fr]
    demo._build()
    return got, demo


def test_full_chain_decodes_every_demo_frame():
    got, demo = _run_chain(1024000, 60)
    assert sorted(got) == sorted(demo.frames)
    kinds = {parse_aprs(ax25.parse_frame(f))["type"] for f in got}
    assert {"position", "mic-e", "weather", "message", "object", "status", "telemetry"} <= kinds


def test_full_chain_2400k_first_frames():
    got, demo = _run_chain(2400000, 14)                                  # frames sent before t = 12 s
    want = [f for f, tx in zip(demo.frames, demo.script) if tx["t"] < 12.0]
    assert sorted(got) == sorted(want) and len(want) >= 4


def test_chain_afc_follows_receiver_offset():
    """Receiver centre 3.5 kHz away from the nominal channel: the chain's nominal offset is wrong, the AFC pulls it in."""
    fs = 1024000
    dev, demo = _demo_device()
    center = 144.8e6 + 0.25 * fs
    dev.open(center, fs)
    chain = AprsChain(fs, 144.8e6 - center + 3500.0)                     # mixer 3.5 kHz off the signal
    got = []
    for _ in range(14 * 10):
        _, fr = chain.process(dev.read(fs // 10))
        got += [f["frame"] for f in fr]
    demo._build()
    want = [f for f, tx in zip(demo.frames, demo.script) if tx["t"] < 12.0]
    assert len(got) >= len(want) - 1 and abs(chain.afc_hz + 3500.0) < 1500, (len(got), chain.afc_hz)


# ------------------------------------------------------------------ app end to end

def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 90))


class Env:
    def __init__(self):
        self.app = AprsApp(None)
        self.manager = DeviceManager(self._factory)
        self.app.manager = self.manager

    def _factory(self):
        dev = SyntheticDevice(realtime=False)
        self.app.demo_install(dev)
        return dev

    async def __aenter__(self):
        main = web.Application()
        main.add_subapp("/aprs/", self.app.subapp())
        self.client = TestClient(TestServer(main))
        await self.client.start_server()
        return self

    async def __aexit__(self, *exc):
        await self.client.close()
        await self.app.shutdown()


async def _collect(ws, until, timeout=40.0):
    got = {"json": [], "S": [], "A": []}
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        try:
            m = await ws.receive(timeout=1.0)
        except asyncio.TimeoutError:
            continue
        if m.type == WSMsgType.TEXT:
            got["json"].append(json.loads(m.data))
        elif m.type == WSMsgType.BINARY:
            got.setdefault(chr(m.data[0]), []).append(m.data)
        else:
            break
        if until(got):
            break
    return got


def test_app_websocket_packets_stations_audio_spectrum_and_http():
    async def go():
        async with Env() as env:
            ws = await env.client.ws_connect("/aprs/ws")
            await ws.send_json({"type": "home", "lat": 40.4168, "lon": -3.7038})
            await ws.send_json({"type": "audio", "enabled": True})
            got = await _collect(ws, lambda g: len([m for m in g["json"] if m["type"] == "packet"]) >= 16)
            pk = [m for m in got["json"] if m["type"] == "packet"]
            assert len(pk) == 16
            assert pk[0]["raw"].startswith("EA4XYZ-9>APRS,WIDE1-1*,WIDE2-1:=") and pk[0]["id"] == 1
            assert {p["ptype"] for p in pk} >= {"position", "mic-e", "weather", "message", "object", "status", "telemetry"}
            st = [m for m in got["json"] if m["type"] == "state"][-1]
            assert st["hardware"]["kind"] == "synthetic" and st["channel"]["freq_hz"] == 144.8e6 and st["error"] is None
            assert st["stats"]["decoded"] >= 15 and st["home"] == {"lat": 40.4168, "lon": -3.7038}
            stations = None
            for _ in range(10):
                got2 = await _collect(ws, lambda g: any(m["type"] == "stations" for m in g["json"]), timeout=5)
                got["json"] += got2["json"]
                got["S"] += got2["S"]
                got["A"] += got2["A"]
                s_msgs = [m for m in got["json"] if m["type"] == "stations"]
                if s_msgs:
                    stations = {s["call"]: s for s in s_msgs[-1]["stations"]}
                    if len(stations) >= 8:
                        break
            assert {"EA4XYZ-9", "EB1ABC-7", "EC4WX-13", "EA4DIG-1", "LEADER"} <= set(stations)
            assert stations["EA4DIG-1"]["digi"] and stations["EC4WX-13"]["weather"]["temp_c"] == 25.0
            assert stations["LEADER"]["object"] and stations["EA4XYZ-9"]["distance_km"] > 0
            assert len(stations["EA4XYZ-9"]["track"]) >= 1
            assert got["S"] and got["A"]
            hdr = struct.unpack("<BfH", got["S"][0][:7])
            assert hdr[0] == ord("S") and hdr[1] == 4000.0 and len(got["S"][0]) == 7 + hdr[2]
            ahdr = struct.unpack("<BIB", got["A"][0][:6])
            assert ahdr == (ord("A"), 48000, 1) and len(got["A"][0]) == 6 + 2400 * 2
            r = await env.client.get("/aprs/api/packets.json")
            assert len(await r.json()) >= 16
            r = await env.client.get("/aprs/api/packets.json?format=csv")
            assert (await r.text()).splitlines()[0].startswith("id,time,src")
            r = await env.client.get("/aprs/api/stations.json")
            assert {s["call"] for s in await r.json()} >= {"EA4XYZ-9", "LEADER"}
            r = await env.client.get("/aprs/api/stations.kml")
            assert "<Placemark>" in await r.text()
            r = await env.client.get("/aprs/api/messages.json")
            msgs = await r.json()
            assert [m["kind"] for m in msgs].count("ack") >= 2 and any(m["text"] and "copy" in m["text"] for m in msgs)
            r = await env.client.get("/aprs/")
            assert r.status == 200
            await ws.send_json({"type": "clear"})
            await ws.send_json({"type": "nonsense"})
            got = await _collect(ws, lambda g: any(m["type"] == "error" for m in g["json"]), timeout=5)
            assert any(m["type"] == "error" for m in got["json"])
            await ws.close()
    run(go())


def test_app_channel_change_retunes_and_out_of_band_is_reported():
    async def go():
        async with Env() as env:
            ws = await env.client.ws_connect("/aprs/ws")
            await _collect(ws, lambda g: any(m["type"] == "state" and m["hardware"]["kind"] == "synthetic" for m in g["json"]), 10)
            await ws.send_json({"type": "channel", "freq_hz": 144.39e6})
            got = await _collect(ws, lambda g: any(m["type"] == "state" and m["channel"]["freq_hz"] == 144.39e6 for m in g["json"]), 10)
            st = [m for m in got["json"] if m["type"] == "state" and m["channel"]["freq_hz"] == 144.39e6][-1]
            assert st["channel"]["out_of_span"] is False and abs(st["hardware"]["center_hz"] - (144.39e6 + 0.25 * 1024000)) < 1
            await ws.send_json({"type": "hardware", "center_hz": 100e6})
            got = await _collect(ws, lambda g: any(m["type"] == "state" and m["channel"]["out_of_span"] for m in g["json"]), 10)
            assert any(m["type"] == "state" and m["channel"]["out_of_span"] for m in got["json"])
            await ws.close()
    run(go())
