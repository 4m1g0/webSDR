"""Transmit app: IQ capture, library, trim, resampling and replay.  Stand-in tools / devices only: no radio is involved."""
import asyncio
import io
import json
import os
import time
import zipfile

import numpy as np
import pytest
from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from test_tx import Env, args_of, atest, env, fake, make_manager, opt, post, Other  # noqa: F401
from websdr.apps.tx import sources as S
from websdr.apps.tx.app import TxApp
from websdr.apps.tx.library import Library, LibraryError
from websdr.device import DeviceManager, SdrDevice, Slot


def tone_cs8(n, rate, f, amp=100.0, burst=None, noise=1.5, seed=3):
    """cs8 bytes: noise plus a tone at ``f`` Hz, optionally only between burst=(t0, t1) seconds."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) / rate
    z = amp * np.exp(2j * np.pi * f * t)
    if burst:
        z = z * ((t >= burst[0]) & (t < burst[1]))
    z = z + noise * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    out = np.empty(2 * n, np.int8)
    out[0::2], out[1::2] = np.clip(np.rint(z.real), -127, 127), np.clip(np.rint(z.imag), -127, 127)
    return out.tobytes()


def add(lib, tmp_path, data, rate=250_000, centre=868.3e6, kind="file", name="t"):
    p = tmp_path / "src.cs8"
    p.write_bytes(data)
    return lib.import_file(p, "cs8", centre, rate, name, source_kind=kind)


@pytest.fixture
def lib(tmp_path):
    return Library(tmp_path / "lib")


def iq8(b):
    x = np.frombuffer(b, np.int8).astype(np.float64)
    return x[0::2] + 1j * x[1::2]


def peak_hz(z, rate):
    sp = np.abs(np.fft.fft(z * np.hanning(len(z))))
    return np.fft.fftfreq(len(z), 1 / rate)[np.argmax(sp)]


# ------------------------------------------------------------------------------------------------ library
def test_library_crud_and_sidecar(lib, tmp_path):
    m = add(lib, tmp_path, tone_cs8(50_000, 250_000, 20_000), name="remote <b>1</b>")
    assert m["format"] == "cs8" and m["n_samples"] == 50_000 and m["sample_rate"] == 250_000 and m["centre_hz"] == 868.3e6
    assert abs(m["duration_s"] - 0.2) < 1e-9 and m["scale"] == 1.0 and m["origin"] == "import"
    assert (lib.dir / f"{m['id']}.cs8").stat().st_size == 100_000 and json.loads((lib.dir / f"{m['id']}.json").read_text())["id"] == m["id"]
    u = lib.update(m["id"], name="Garage", note="button A", centre_hz=868.35e6)
    assert u["name"] == "Garage" and u["note"] == "button A" and u["centre_hz"] == 868.35e6
    with pytest.raises(LibraryError):
        lib.update(m["id"], sample_rate=-5)
    assert [x["id"] for x in lib.list()] == [m["id"]]
    lib.delete(m["id"])
    assert lib.list() == [] and not list(lib.dir.glob("*.cs8")) and not list(lib.dir.glob("*.json"))
    with pytest.raises(LibraryError, match="no such"):
        lib.get(m["id"])


@pytest.mark.parametrize("bad", ["../x", "..", "a/b", "a\\b", "", "x" * 80, "../../etc/passwd", "a.cs8", "%2e%2e"])
def test_library_ids_cannot_escape(lib, bad):
    for fn in (lib.get, lib.path, lib.delete, lib.preview):
        with pytest.raises(LibraryError):
            fn(bad)


def test_occupied_bandwidth_ignores_dc_and_measures_the_tone(lib, tmp_path):
    z = np.frombuffer(tone_cs8(100_000, 2_400_000, 20_000, burst=(0.0, 1)), np.int8)
    m = add(lib, tmp_path, z.tobytes(), rate=2_400_000)
    occ = m["occupied"]
    assert occ["lo_hz"] < 20_000 < occ["hi_hz"] and occ["width_hz"] < 20_000        # not the whole 2.4 MHz
    dc = np.frombuffer(tone_cs8(100_000, 2_400_000, 0, amp=0), np.int8).astype(np.int16)
    dc[0::2] += 60                                                                  # noise plus an RTL-style DC spike: no signal
    assert add(lib, tmp_path, dc.astype(np.int8).tobytes(), rate=2_400_000)["occupied"]["width_hz"] >= 1_500_000


def test_trim_and_auto_trim(lib, tmp_path):
    rate = 250_000
    m = add(lib, tmp_path, tone_cs8(rate, rate, 30_000, burst=(0.40, 0.50)))
    a = lib.auto_trim(m["id"], threshold_db=10, margin_ms=2)
    assert abs(a["start_s"] - 0.398) < 0.003 and abs(a["end_s"] - 0.502) < 0.003 and "capture" not in a
    saved = lib.auto_trim(m["id"], save=True, name="burst")["capture"]
    assert saved["origin"] == "trim" and saved["parent"] == m["id"] and saved["name"] == "burst" and saved["centre_hz"] == m["centre_hz"]
    assert abs(saved["duration_s"] - 0.104) < 0.006
    t = lib.trim(m["id"], 0.40, 0.45)
    assert t["n_samples"] == int(0.05 * rate) and abs(peak_hz(iq8((lib.dir / f"{t['id']}.cs8").read_bytes()), rate) - 30_000) < 100
    with pytest.raises(LibraryError, match="too short"):
        lib.trim(m["id"], 0.1, 0.1)
    quiet = add(lib, tmp_path, tone_cs8(rate, rate, 0, amp=0))
    with pytest.raises(LibraryError, match="no burst"):
        lib.auto_trim(quiet["id"], threshold_db=10)


def test_preview_shows_the_burst(lib, tmp_path):
    m = add(lib, tmp_path, tone_cs8(250_000, 250_000, 30_000, burst=(0.4, 0.5)))
    pv = lib.preview(m["id"])
    p = np.array(pv["power_db"])
    assert abs(pv["duration_s"] - 1.0) < 1e-6 and p[int(0.45 * len(p))] > p[int(0.1 * len(p))] + 20
    sp = pv["spec"]
    import base64
    img = np.frombuffer(base64.b64decode(sp["data"]), np.uint8).reshape(sp["rows"], sp["cols"])
    col = img[int(0.45 * sp["rows"])].argmax()
    assert abs((col - sp["cols"] / 2) / sp["cols"] * 250_000 - 30_000) < 3_000


# ------------------------------------------------------------------------------------------------ resampling / replay source
def play(src, n_calls=100000):
    out = []
    while True:
        d = src.read(200_000)
        if not d:
            break
        out.append(d)
    return b"".join(out)


def test_replay_resampling_preserves_tone_frequency_and_level(lib, tmp_path):
    rate, f = 250_000, 30_000.0
    m = add(lib, tmp_path, tone_cs8(300_000, rate, f, amp=100.0, noise=0.0))
    src = S.ReplaySource(lib.path(m["id"]), m)
    assert src.rate == 2_000_000 and src.up == 8
    z = iq8(play(src))
    assert len(z) == 300_000 * 8
    mid = z[10_000:-10_000]
    seg = mid[: 1 << 20]
    assert abs(peak_hz(seg, 2_000_000) - f) < 100                              # frequency preserved
    assert abs(np.abs(mid).mean() - 100.0) < 3.0                              # level preserved
    assert np.abs(mid).std() < 3.0                                             # block borders do not show (131072-sample blocks)
    inst = np.abs(np.abs(z[130_000 * 8 - 40: 130_000 * 8 + 40]) - 100)
    assert inst.max() < 5


def test_replay_rates():
    assert S.replay_rate(250_000) == (2_000_000, 8) and S.replay_rate(1_024_000) == (2_048_000, 2)
    assert S.replay_rate(2_400_000) == (2_400_000, 1) and S.replay_rate(1_800_000) == (3_600_000, 2)
    with pytest.raises(ValueError):
        S.replay_rate(25_000_000)


def test_replay_passthrough_repeats_gap_loop_amplitude(lib, tmp_path):
    data = tone_cs8(1000, 2_500_000, 100_000, amp=60, noise=0)
    m = add(lib, tmp_path, data, rate=2_500_000)
    p = lib.path(m["id"])
    assert play(S.ReplaySource(p, m)) == data                                  # same rate: untouched bytes
    out = play(S.ReplaySource(p, m, repeats=3, gap_s=0.001))
    gap = int(0.001 * 2_500_000)
    assert len(out) == 2 * (3 * 1000 + 2 * gap)
    assert out[: 2000] == data and out[2000: 2000 + 2 * gap] == bytes(2 * gap) and out[2000 + 2 * gap: 4000 + 2 * gap] == data
    lp = S.ReplaySource(p, m, loop=True)
    got = lp.read(2500)
    assert len(got) == 5000 and got == data * 2 + data[:1000] and lp.passes == 2
    half = np.frombuffer(play(S.ReplaySource(p, m, amplitude=0.5)), np.int8).astype(int)
    assert np.max(np.abs(half - np.frombuffer(data, np.int8) // 2)) <= 1
    over = np.frombuffer(play(S.ReplaySource(p, m, amplitude=4.0)), np.int8)
    assert over.max() <= 127 and over.min() >= -127
    s = S.ReplaySource(p, m, duration_s=0.0002)
    assert len(play(s)) == 2 * 500


def test_replay_range_uses_the_occupied_bandwidth(lib, tmp_path):
    m = add(lib, tmp_path, tone_cs8(100_000, 2_400_000, 10_000, burst=(0, 1)), rate=2_400_000)
    s = S.ReplaySource(lib.path(m["id"]), m)
    assert s.hi_offset_hz - s.lo_offset_hz < 30_000 < 2_400_000
    m2 = lib.update(m["id"])
    m2["occupied"] = None
    assert S.ReplaySource(lib.path(m["id"]), {**m, "occupied": None}).hi_offset_hz == 1_200_000       # unknown: the whole rate


# ------------------------------------------------------------------------------------------------ capture
class FakeRtl(SdrDevice):
    """Deterministic 8-bit device that converts like RtlTcpDevice does."""
    kind, name = "rtl", "Fake RTL"

    def __init__(self):
        super().__init__()
        self.u8 = np.random.default_rng(5).integers(0, 256, 2 * 4_000_000, dtype=np.uint8)
        self.pos = 0
        self.closed = False

    def open(self, centre, rate, gain=None, ppm=0):
        self.centre, self.rate, self.gain, self.pos = centre, rate, gain, 0

    def read(self, n):
        if self.pos + 2 * n > len(self.u8):                  # an endless source, so a test can capture as long as it likes
            self.pos = 0
        raw = self.u8[self.pos: self.pos + 2 * n]
        self.pos += 2 * n
        iq = (raw.astype(np.float32) - 127.5) / 127.5
        return iq[0::2] + 1j * iq[1::2]

    def close(self):
        self.closed = True


class FloatRadio(FakeRtl):
    kind, name = "pluto", "Fake Pluto"

    def read(self, n):
        t = np.arange(self.pos, self.pos + n)
        self.pos += n
        return (0.05 * np.exp(2j * np.pi * 0.01 * t)).astype(np.complex64)


class CapEnv(Env):
    def __init__(self, tmp_path, devices):
        self.tmp_path, self.devices = tmp_path, devices

    def _build(self, tmp_path):
        slots = [Slot(f"{k}0", k, d.name, (lambda d=d: d), index=0, serial="X") for k, d in self.devices.items()]
        from websdr.backends import HackRfDevice
        slots.append(Slot("hackrf0", "hackrf", "HackRF One #0", lambda: HackRfDevice("S0", 0, "HackRF One"), index=0, serial="S0"))
        self.mgr = DeviceManager(slots=slots)
        self.app = TxApp(self.mgr, data_dir=tmp_path / "tx", realtime=False)
        self.client = TestClient(TestServer(self.app.subapp()))


@pytest.fixture
def capenv(fake, tmp_path):
    return CapEnv(tmp_path, {"rtl": FakeRtl(), "pluto": FloatRadio()})


async def wait_capture(app):
    for _ in range(200):
        if not app.status()["capture"]:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("capture did not end")


def atest_cap(fn):
    import functools
    import inspect

    @functools.wraps(fn)
    def wrapper(capenv, fake):
        async def main():
            async with capenv as t:
                await fn(t, fake)
        asyncio.run(asyncio.wait_for(main(), 40))
    wrapper.__signature__ = inspect.Signature([inspect.Parameter(n, inspect.Parameter.POSITIONAL_OR_KEYWORD) for n in ("capenv", "fake")])
    return wrapper


@atest_cap
async def test_capture_rtl_is_the_exact_xor_conversion(env, fake):
    app, mgr, client = env
    s, b = await post(client, "/api/capture/start", {"device": "rtl0", "centre_hz": 433.92e6, "sample_rate": 250000, "gain": 30,
                                                     "duration_s": 0.4, "name": "remote", "note": "n"})
    assert s == 200 and b["running"] and mgr.slot("rtl0").lease.app is app
    await wait_capture(app)
    await asyncio.sleep(0.1)
    last = app.status()["last_capture"]
    assert last["reason"] == "duration reached" and mgr.slot("rtl0").lease is None
    m = last["capture"]
    assert m["n_samples"] == 100_000 and m["centre_hz"] == 433.92e6 and m["sample_rate"] == 250000 and m["gain"] == 30
    assert m["source"] == "Fake RTL" and m["source_kind"] == "rtl" and m["name"] == "remote" and m["note"] == "n" and m["scale"] == 1.0
    assert abs(m["start_time"] - time.time()) < 30 and m["origin"] == "capture" and m["duration_s"] == 0.4
    got = np.frombuffer((app.library.dir / f"{m['id']}.cs8").read_bytes(), np.uint8)
    assert np.array_equal(got, FakeRtl().u8[:200_000] ^ 0x80)                       # lossless: u8 xor 0x80
    assert app.library.list()[0]["id"] == m["id"]


@atest_cap
async def test_capture_float_radio_is_peak_normalised_with_scale(env, fake):
    app, mgr, client = env
    s, b = await post(client, "/api/capture/start", {"device": "pluto0", "centre_hz": 868e6, "sample_rate": 500000, "duration_s": 0.2})
    assert s == 200
    await wait_capture(app)
    await asyncio.sleep(0.1)
    m = app.status()["last_capture"]["capture"]
    z = iq8((app.library.dir / f"{m['id']}.cs8").read_bytes())
    assert m["source_kind"] == "pluto" and abs(m["scale"] - 0.05) < 0.002 and np.abs(z.real).max() >= 126
    assert not list(app.library.dir.glob("*.cf32")) and not list(app.library.dir.glob("*.part"))


@atest_cap
async def test_capture_from_hackrf_tool_and_exclusive_lease(env, fake):
    app, mgr, client = env
    s, b = await post(client, "/api/capture/start", {"device": "hackrf0", "centre_hz": 868.3e6, "sample_rate": 2_000_000, "duration_s": 0.5})
    assert s == 200 and mgr.slot("hackrf0").lease.app is app
    s2, b2 = await post(client, "/api/start", {"function": "tone", "freq_hz": 868.3e6, "ack": {"legislation": True}})
    assert s2 == 409 and "capture" in b2["error"]                                  # exclusive: no TX while capturing
    s3, b3 = await post(client, "/api/capture/start", {"device": "rtl0", "centre_hz": 100e6, "sample_rate": 250000})
    assert s3 == 409
    await wait_capture(app)
    await asyncio.sleep(0.1)
    m = app.status()["last_capture"]["capture"]
    a = [l.split() for l in fake[0].read_text().splitlines() if l][-1]
    assert a[a.index("-r") + 1] == "-" and a[a.index("-f") + 1] == "868300000" and a[a.index("-s") + 1] == "2000000"
    z = iq8((app.library.dir / f"{m['id']}.cs8").read_bytes())
    assert m["source_kind"] == "hackrf" and abs(peak_hz(z[:65536], 2_000_000) - 100_000) < 200 and np.abs(z.real).max() == 100
    assert mgr.slot("hackrf0").lease is None


@atest_cap
async def test_capture_stop_deactivate_limits_and_errors(env, fake):
    app, mgr, client = env
    dev = mgr.slot("rtl0").make()
    s, b = await post(client, "/api/capture/start", {"device": "rtl0", "centre_hz": 433.92e6, "sample_rate": 250000})
    assert s == 200
    await asyncio.sleep(0.2)
    s, b = await post(client, "/api/capture/stop", {})
    assert s == 200 and not b["capture"] and b["last_capture"]["reason"] == "stopped" and b["last_capture"]["capture"]["n_samples"] > 0
    assert mgr.slot("rtl0").lease is None and dev.closed
    await post(client, "/api/settings", {"capture_max_s": 0.5})
    await post(client, "/api/capture/start", {"device": "rtl0", "centre_hz": 433.92e6, "sample_rate": 250000})
    await wait_capture(app)
    await asyncio.sleep(0.1)
    assert app.status()["last_capture"]["reason"] == "size limit reached" and app.status()["last_capture"]["capture"]["n_samples"] == 125_000
    assert (await post(client, "/api/settings", {"capture_max_mb": -3}))[0] == 400
    await post(client, "/api/settings", {"capture_max_s": 600})
    await post(client, "/api/capture/start", {"device": "rtl0", "centre_hz": 433.92e6, "sample_rate": 250000})
    await asyncio.sleep(0.1)
    await app.deactivate()                                                      # leaving the app / revoked lease: saved and released
    assert not app.status()["capture"] and mgr.slot("rtl0").lease is None and app.status()["last_capture"]["capture"]
    for bad in ({}, {"centre_hz": 100e6}, {"centre_hz": 100e6, "sample_rate": 10}, {"centre_hz": 100e6, "sample_rate": 250000, "device": "nope"},
                {"centre_hz": "x", "sample_rate": 250000}, {"centre_hz": 100e6, "sample_rate": 250000, "gain": 500}):
        assert (await post(client, "/api/capture/start", bad))[0] == 400, bad
    other = Other()
    await mgr.acquire(other, device="rtl0")
    s, b = await post(client, "/api/capture/start", {"device": "rtl0", "centre_hz": 100e6, "sample_rate": 250000})
    assert s == 409 and b["busy"] == "rtl0" and other.deactivated == 0


@atest_cap
async def test_replay_from_library_is_prefilled_from_the_sidecar_and_gated(env, fake):
    app, mgr, client = env
    m = add(app.library, fake[0].parent, tone_cs8(250_000, 250_000, 30_000, burst=(0.4, 0.5)), centre=868.3e6, kind="rtl")
    body = {"function": "replay", "capture": m["id"], "tx_gain": 5}
    s, b = await post(client, "/api/start", body)                               # no confirmation: refused, nothing spawned
    assert s == 403 and b["missing"] == ["legislation"] and args_of(fake[0]) == [] and mgr.slot("hackrf0").lease is None
    s, g = await post(client, "/api/gate", body)
    assert g["tx_rate"] == 2_000_000 and any("RTL-SDR" in n for n in g["notes"]) and any("Resampled" in n for n in g["notes"])
    assert any("rolling" in n.lower() for n in g["notes"])
    assert g["hi_hz"] - g["lo_hz"] < 100_000                                      # occupied bandwidth, not the 2 MHz TX rate
    s, b = await post(client, "/api/start", {**body, "ack": {"legislation": True}, "freq_offset_hz": 25000, "repeats": 2, "gap_s": 0.01})
    assert s == 200 and b["tx"]["function"] == "replay" and mgr.slot("hackrf0").lease.app is app
    await asyncio.sleep(0.3)
    a = args_of(fake[0])[-1]
    assert opt(a, "-f") == "868325000" and opt(a, "-s") == "2000000" and opt(a, "-x") == "5" and "-t" in a
    s, b = await post(client, "/api/capture/start", {"device": "rtl0", "centre_hz": 100e6, "sample_rate": 250000})
    assert s == 409                                                              # no capture while transmitting
    await post(client, "/api/stop", {})
    assert mgr.slot("hackrf0").lease is None
    rows = (await (await client.get("/api/log")).json())["transmissions"]
    assert rows[0]["function"] == "replay" and rows[0]["parameters"]["capture"] == m["id"] and rows[0]["parameters"]["repeats"] == 2
    s, b = await post(client, "/api/start", {"function": "replay", "capture": "../../x", "ack": {"legislation": True}})
    assert s == 400
    s, b = await post(client, "/api/start", {**body, "ack": {"legislation": True}, "amplitude": 50})
    assert s == 400
    assert (await client.delete(f"/api/library/{m['id']}")).status == 200


@atest_cap
async def test_replay_gate_uses_occupied_range_and_gnss_needs_conducted(env, fake):
    app, mgr, client = env
    narrow = add(app.library, fake[0].parent, tone_cs8(120_000, 2_400_000, 10_000, burst=(0, 1)), rate=2_400_000, centre=145.5e6)
    s, g = await post(client, "/api/gate", {"function": "replay", "capture": narrow["id"]})
    assert g["amateur"] == "2 m" and g["missing"] == ["licence"]               # the 2.4 MHz rate alone would cross the band edges
    gps = add(app.library, fake[0].parent, tone_cs8(120_000, 2_600_000, 10_000, burst=(0, 1)), rate=2_600_000, centre=1575.42e6)
    s, b = await post(client, "/api/start", {"function": "replay", "capture": gps["id"], "ack": {"legislation": True}})
    assert s == 403 and b["missing"] == ["gnss_conducted"]
    s, b = await post(client, "/api/start", {"function": "replay", "capture": gps["id"], "loop": True,
                                             "ack": {"legislation": True, "gnss_conducted": True}})
    assert s == 200
    await post(client, "/api/stop", {})


# ------------------------------------------------------------------------------------------------ library API
@atest_cap
async def test_library_api_crud_trim_download_and_traversal(env, fake):
    app, mgr, client = env
    m = add(app.library, fake[0].parent, tone_cs8(250_000, 250_000, 30_000, burst=(0.4, 0.5)))
    i = m["id"]
    lst = await (await client.get("/api/library")).json()
    assert [c["id"] for c in lst["captures"]] == [i]
    s, u = await post(client, f"/api/library/{i}", {"name": "Door", "note": "x", "centre_hz": 868.35e6})
    assert s == 200 and u["name"] == "Door"
    pv = await (await client.get(f"/api/library/{i}/preview")).json()
    assert pv["n_samples"] == 250_000 and len(pv["power_db"]) > 100
    s, a = await post(client, f"/api/library/{i}/autotrim", {"threshold_db": 10, "margin_ms": 2})
    assert s == 200 and 0.39 < a["start_s"] < 0.41
    s, a = await post(client, f"/api/library/{i}/autotrim", {"save": True, "name": "just the burst"})
    assert a["capture"]["name"] == "just the burst"
    s, t = await post(client, f"/api/library/{i}/trim", {"start_s": 0.4, "end_s": 0.45})
    assert s == 200 and t["n_samples"] == 12_500
    assert (await post(client, f"/api/library/{i}/trim", {"start_s": 0.5, "end_s": 0.4}))[0] == 400
    r = await client.get(f"/api/library/{i}/download")
    assert r.status == 200 and len(await r.read()) == 500_000 and i in r.headers["Content-Disposition"]
    r = await client.get(f"/api/library/{i}/download?what=meta")
    assert (await r.json())["name"] == "Door"
    outside = fake[0].parent / "tx" / "settings.json"
    outside.write_text("{}")
    for bad in ("..%2fsettings", "..%2f..%2fargs.txt", "%2e%2e", "a%5cb"):
        for call in (client.get(f"/api/library/{bad}"), client.get(f"/api/library/{bad}/download"), client.delete(f"/api/library/{bad}"),
                     client.get(f"/api/library/{bad}/preview")):
            assert (await call).status in (400, 404), bad
    assert outside.exists()
    assert (await client.delete(f"/api/library/{t['id']}")).status == 200
    assert (await client.delete(f"/api/library/{t['id']}")).status == 404


@atest_cap
async def test_library_import_raw_manual_zip_and_fm_sidecar(env, fake):
    app, mgr, client = env
    u8 = np.random.default_rng(2).integers(0, 256, 2 * 20_000, dtype=np.uint8)
    # raw cu8 with manually entered frequency / rate
    fd = FormData()
    fd.add_field("file", u8.tobytes(), filename="../../remote.cu8")
    fd.add_field("freq_hz", "433920000"); fd.add_field("sample_rate", "250000"); fd.add_field("name", "Manual")
    r = await client.post("/api/library/import", data=fd)
    m = await r.json()
    assert r.status == 200 and m["centre_hz"] == 433.92e6 and m["sample_rate"] == 250000 and m["name"] == "Manual" and m["scale"] == 1.0
    assert np.array_equal(np.frombuffer(app.library.path(m["id"]).read_bytes(), np.uint8), u8 ^ 0x80)
    # missing rate -> a clear error, nothing stored
    fd = FormData(); fd.add_field("file", u8.tobytes(), filename="x.cu8"); fd.add_field("freq_hz", "433920000")
    r = await client.post("/api/library/import", data=fd)
    assert r.status == 400 and "sample rate" in (await r.json())["error"] and len(app.library.list()) == 1
    # an FM-tab raw export: zip with cu8 + sidecar (center_hz / sample_rate)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("fm_x.cu8", u8.tobytes())
        z.writestr("fm_x.cu8.json", json.dumps({"generator": "websdr fm rewind", "kind": "raw", "format": "cu8", "center_hz": 100.1e6,
                                                 "sample_rate": 1024000, "n_samples": 20000, "start_time": 1700000000.0}))
    fd = FormData(); fd.add_field("file", buf.getvalue(), filename="fm_export.zip")
    m = await (await client.post("/api/library/import", data=fd)).json()
    assert m["centre_hz"] == 100.1e6 and m["sample_rate"] == 1024000 and m["n_samples"] == 20_000 and m["start_time"] == 1700000000.0
    # a cs16 channel export with a separate sidecar file, scaled to the peak
    s16 = (np.random.default_rng(4).integers(-3000, 3000, 2 * 5000)).astype("<i2")
    fd = FormData()
    fd.add_field("file", s16.tobytes(), filename="chan.cs16")
    fd.add_field("sidecar", json.dumps({"kind": "channel", "format": "cs16", "center_hz": 868.95e6, "sample_rate": 240000,
                                        "scale_applied": 3.0}), filename="chan.cs16.json")
    m = await (await client.post("/api/library/import", data=fd)).json()
    got = np.frombuffer(app.library.path(m["id"]).read_bytes(), np.int8)
    assert m["centre_hz"] == 868.95e6 and m["sample_rate"] == 240000 and np.abs(got).max() == 127 and abs(m["scale"] - np.abs(s16).max() / 32768) < 1e-9
    # no stray files outside the library / tmp, and the traversal name did not create anything
    assert not (fake[0].parent / "remote.cu8").exists() and not list((app.data_dir / "tmp").glob("*"))
    fd = FormData(); fd.add_field("file", b"zz", filename="w.txt")
    assert (await client.post("/api/library/import", data=fd)).status == 400


@atest_cap
async def test_send_burst_from_sensors_app(env, fake):
    app, mgr, client = env
    u8 = np.random.default_rng(9).integers(0, 256, 2 * 5000, dtype=np.uint8).tobytes()
    m = app.add_capture_bytes(u8, "cu8", 433.92e6, 250000, "433 sensors burst 7", "", "433 MHz sensors app")
    assert m["n_samples"] == 5000 and m["centre_hz"] == 433.92e6 and m["source"] == "433 MHz sensors app"
    from websdr.apps.ism.app import IsmApp
    assert hasattr(IsmApp, "attach_tx")
