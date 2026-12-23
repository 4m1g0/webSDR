"""Transmit app: gate logic, waveforms, IQ file formats, exclusive lease, log/CSV and the HTTP API.

Everything runs against the stand-in ``hackrf_transfer`` in tests/fakebin (TX mode records its arguments and the bytes it
receives) or the demo transmitter.  No radio is involved and nothing is ever transmitted."""
import asyncio
import csv
import io
import json
import os
import struct
import time
import wave
from pathlib import Path

import numpy as np
import pytest
from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.tx import sources as S
from websdr.apps.tx.app import TxApp
from websdr.apps.tx.gate import Authorization, Gate, GateError, Settings
from websdr.apps.tx.txlog import TxLog
from websdr.device import DeviceManager, Slot
from websdr.tx_backend import DemoTransmitter, HackRfTransmitter, TxError

FAKE = str(Path(__file__).parent / "fakebin")
RATE = 2_000_000


@pytest.fixture
def fake(monkeypatch, tmp_path):
    log, dump = tmp_path / "args.txt", tmp_path / "dump.bin"
    log.write_text("")
    monkeypatch.setenv("PATH", FAKE + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_TX_DUMP", str(dump))
    monkeypatch.delenv("FAKE_FAIL", raising=False)
    return log, dump


def args_of(log):
    return [l.split() for l in log.read_text().splitlines() if l]


def opt(a, k):
    return a[a.index(k) + 1]


def iq(data: bytes) -> np.ndarray:
    x = np.frombuffer(data, np.int8).astype(np.float64)
    return x[0::2] + 1j * x[1::2]


def inst_freq(z, rate, smooth=400):
    """Instantaneous frequency; 8-bit quantisation makes it noisy sample to sample, so it is averaged over ``smooth`` samples."""
    f = np.diff(np.unwrap(np.angle(z))) * rate / (2 * np.pi)
    return np.convolve(f, np.ones(smooth) / smooth, mode="valid")


@pytest.fixture
def gate(tmp_path):
    return Gate(Settings(tmp_path / "settings.json"))


# ------------------------------------------------------------------------------------------------ gate

def test_amateur_band_needs_licence_flag_not_legislation(gate):
    with pytest.raises(GateError) as e:
        gate.authorize(145.5e6, 145.5e6, {"legislation": True})        # the legislation tick does not replace the licence
    assert e.value.missing == ["licence"]
    gate.settings.update(licence=True, callsign="ea4xyz")
    a = gate.authorize(145.5e6, 145.5e6, {})
    assert a.amateur == "2 m" and a.covers(145.5e6, 145.5e6)
    assert gate.settings.data["callsign"] == "EA4XYZ"


@pytest.mark.parametrize("f", [1.9e6, 3.6e6, 7.1e6, 14.2e6, 28.5e6, 51e6, 70.2e6, 144.8e6, 433.5e6, 1296e6, 2400e6])
def test_amateur_bands_recognised(gate, f):
    assert gate.describe(f, f)["amateur"] is not None and "licence" in gate.describe(f, f)["missing"]


def test_other_band_needs_legislation_confirmation_remembered_per_band(gate):
    with pytest.raises(GateError) as e:
        gate.authorize(868.3e6, 868.3e6, {})
    assert e.value.missing == ["legislation"]
    with pytest.raises(GateError):
        gate.authorize(868.3e6, 868.3e6, {"legislation": "yes"})     # must be a real true
    gate.authorize(868.3e6, 868.3e6, {"legislation": True})
    gate.authorize(868.1e6, 868.5e6, {})                              # same band, remembered for the session
    with pytest.raises(GateError):
        gate.authorize(915.0e6, 915.0e6, {})                          # another band is not
    assert gate.session_bands() == ["SRD 868 MHz"]
    assert Gate(gate.settings).describe(868.3e6, 868.3e6)["missing"] == ["legislation"]    # not persisted


def test_licence_does_not_open_other_bands(gate):
    gate.settings.update(licence=True)
    assert gate.describe(868e6, 868e6)["missing"] == ["legislation"]


def test_range_leaving_the_amateur_band_is_not_amateur(gate):
    gate.settings.update(licence=True)
    d = gate.describe(145.9e6, 146.2e6)
    assert d["amateur"] is None and d["missing"] == ["legislation"]


def test_gnss_requires_conducted_confirmation_every_time(gate):
    with pytest.raises(GateError) as e:
        gate.authorize(1575.42e6, 1575.42e6, {})
    assert set(e.value.missing) == {"legislation", "gnss_conducted"}
    with pytest.raises(GateError) as e:
        gate.authorize(1575.42e6, 1575.42e6, {"legislation": True})
    assert e.value.missing == ["gnss_conducted"]
    d = gate.describe(1575.42e6, 1575.42e6, {"legislation": True, "gnss_conducted": True})
    assert d["allowed"] and d["gnss"] and "protected band" in d["warnings"][0]
    gate.authorize(1575.42e6, 1575.42e6, {"legislation": True, "gnss_conducted": True})
    with pytest.raises(GateError) as e:                               # legislation is remembered, conducted is not
        gate.authorize(1575.42e6, 1575.42e6, {})
    assert e.value.missing == ["gnss_conducted"]


def test_gnss_range_overlapping_edge_and_amateur_23cm(gate):
    assert gate.describe(1558e6, 1560e6)["gnss"]                     # touches the band edge
    assert not gate.describe(1500e6, 1510e6)["gnss"]
    d = gate.describe(1270e6, 1270e6)                                # 23 cm amateur and GNSS E6 at once: both gates apply
    assert d["amateur"] == "23 cm" and d["gnss"] and set(d["missing"]) == {"licence", "gnss_conducted"}
    gate.settings.update(licence=True)
    assert gate.describe(1270e6, 1270e6, {"gnss_conducted": True})["allowed"]


def test_impossible_frequency_rejected(gate):
    for lo, hi in ((0.5e6, 0.5e6), (7e9, 7e9), (2e6, 1e6)):
        with pytest.raises(ValueError):
            gate.authorize(lo, hi, {"legislation": True})


def test_authorization_cannot_be_forged_and_must_cover_the_range(tmp_path, fake):
    forged = Authorization(1e6, 6e9, "x", None, ())
    assert not forged.covers(100e6, 100e6)
    tx = HackRfTransmitter("", 0, "HackRF One")
    with pytest.raises(TxError, match="not authorised"):
        tx.start(S.ToneSource(0, rate=RATE, duration_s=1), 100e6, 0, False, forged)
    with pytest.raises(TxError, match="not authorised"):
        tx.start(S.ToneSource(0, rate=RATE, duration_s=1), 100e6, 0, False, None)
    g = Gate(Settings(None))
    ok = g.authorize(100e6, 100e6, {"legislation": True})
    with pytest.raises(TxError, match="not authorised"):             # authorised for 100 MHz, asked for 101
        tx.start(S.ToneSource(0, rate=RATE, duration_s=1), 101e6, 0, False, ok)
    assert args_of(fake[0]) == []                                     # no process was ever started


def test_settings_persist(tmp_path):
    s = Settings(tmp_path / "d" / "settings.json")
    s.update(licence=True, callsign="n0call")
    t = Settings(tmp_path / "d" / "settings.json")
    assert t.licence and t.data["callsign"] == "N0CALL"


# ------------------------------------------------------------------------------------------------ waveforms

def take(src, n=1 << 16):
    return iq(src.read(n))


def test_tone_frequency_via_fft():
    z = take(S.ToneSource(250_000.0, 0.0, rate=RATE))
    sp = np.abs(np.fft.fft(z * np.hanning(len(z))))
    assert abs(np.fft.fftfreq(len(z), 1 / RATE)[np.argmax(sp)] - 250_000) < 100
    assert abs(np.abs(z).max() - 127) <= 1


def test_carrier_is_constant_and_level_scales():
    z = take(S.ToneSource(0.0, -6.0, rate=RATE), 4096)
    assert np.all(z.imag == 0) and len(set(z.real)) == 1 and abs(z.real[0] - 127 * 10 ** (-6 / 20)) <= 1


def test_phase_continuous_across_chunks():
    a, b = S.ToneSource(123_456.0, -3, rate=RATE), S.ToneSource(123_456.0, -3, rate=RATE)
    whole = a.read(30000)
    parts = b"".join(b.read(n) for n in (1, 777, 10000, 19222))
    assert whole == parts


def test_duration_limits_the_samples():
    s = S.ToneSource(0, rate=RATE, duration_s=0.01)
    total = sum(len(s.read(7000)) // 2 for _ in range(10))
    assert total == 20000 and s.read(10) == b""


def test_fm_deviation_and_audio_tone():
    z = take(S.FmSource(5000.0, 1000.0, None, 0.0, rate=RATE), 400_000)
    f = inst_freq(z, RATE)
    assert abs(f.max() - 5000 * 0.98) < 300 and abs(f.min() + 5000 * 0.98) < 300      # peak deviation (smoothing trims the peaks)
    sp = np.abs(np.fft.rfft(f - f.mean()))
    assert abs(np.fft.rfftfreq(len(f), 1 / RATE)[np.argmax(sp)] - 1000) < 20


def test_fm_from_wav_file(tmp_path):
    p = tmp_path / "a.wav"
    t = np.arange(48000) / 48000
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000)
        w.writeframes((np.sin(2 * np.pi * 440 * t) * 20000).astype("<i2").tobytes())
    z = take(S.FmSource(3000.0, 1000.0, str(p), 0.0, rate=RATE), 400_000)
    f = inst_freq(z, RATE, 200)
    assert 2400 < f.max() < 3200
    sp = np.abs(np.fft.rfft(f - f.mean()))
    assert abs(np.fft.rfftfreq(len(f), 1 / RATE)[np.argmax(sp)] - 440) < 20
    with pytest.raises(ValueError):
        S.FmSource(wav_path=str(tmp_path / "missing.wav"), rate=RATE)


def test_sweep_is_linear_and_repeats():
    src = S.SweepSource(-400_000.0, 400_000.0, 0.1, 0.0, rate=RATE)
    z = iq(src.read(400_000))                                        # two periods of 0.1 s
    f = inst_freq(z, RATE, 2000)                                     # f[i] ~ frequency at sample i + 1000
    t = np.arange(len(f)) + 1000
    ideal = -400_000 + 800_000 * (t % 200_000) / 200_000
    ok = (t % 200_000 > 4000) & (t % 200_000 < 196_000)              # away from the wrap-around
    assert np.max(np.abs(f - ideal)[ok]) < 8000                      # linear ramp
    assert np.all(np.diff(f[ok][:150_000:2000]) > 0)                 # rising
    assert abs(f[199_000 - 1000]) > 380_000 and f[200_000 - 1000 + 3000] < -380_000     # wraps back to the start
    with pytest.raises(ValueError):
        S.SweepSource(-1.5e6, 0, 1, rate=RATE)
    with pytest.raises(ValueError):
        S.SweepSource(1000, 1000, 1, rate=RATE)


def test_source_validation():
    with pytest.raises(ValueError):
        S.ToneSource(0, rate=500_000)
    with pytest.raises(ValueError):
        S.ToneSource(0.95e6, rate=RATE)


# ------------------------------------------------------------------------------------------------ IQ files

@pytest.fixture
def samples():
    rng = np.random.default_rng(1)
    return rng.integers(-120, 120, 2 * 1000).astype(np.int8)


def write(path, raw):
    Path(path).write_bytes(raw)
    return str(path)


def test_file_formats(tmp_path, samples):
    want = samples.tobytes()
    cs8 = write(tmp_path / "a.cs8", samples.tobytes())
    binf = write(tmp_path / "a.bin", samples.tobytes())
    cu8 = write(tmp_path / "a.cu8", (samples.astype(np.int16) + 128).astype(np.uint8).tobytes())
    cs16 = write(tmp_path / "a.cs16", (samples.astype(np.int16) * 256).astype("<i2").tobytes())
    cf32 = write(tmp_path / "a.cf32", (samples.astype(np.float32) / 127).astype("<f4").tobytes())
    for p in (cs8, binf, cu8, cs16, cf32):
        got = S.FileSource(p, rate=RATE).read(1000)
        assert len(got) == 2000
        assert np.max(np.abs(np.frombuffer(got, np.int8).astype(int) - samples.astype(int))) <= 1, p
    assert S.FileSource(cs8, rate=RATE).read(1000) == want
    assert S.FileSource(write(tmp_path / "x.dat", samples.tobytes()), fmt="cs8", rate=RATE).fmt == "cs8"
    with pytest.raises(ValueError, match="unknown IQ file type"):
        S.FileSource(write(tmp_path / "x.dat", b"1234"), rate=RATE)


def test_file_once_ends_and_drops_partial_sample(tmp_path, samples):
    p = write(tmp_path / "a.cs16", (samples.astype(np.int16) * 256).astype("<i2").tobytes() + b"\x01\x02\x03")   # 3 stray bytes
    s = S.FileSource(p, rate=RATE)
    total = 0
    while True:
        d = s.read(300)
        if not d:
            break
        total += len(d) // 2
    assert total == 1000


def test_file_loops(tmp_path, samples):
    p = write(tmp_path / "a.cs8", samples.tobytes())
    s = S.FileSource(p, loop=True, rate=RATE)
    got = s.read(2500)                                              # 2.5 passes
    assert len(got) == 5000 and got == samples.tobytes() * 2 + samples.tobytes()[:1000] and s.passes == 2


def test_file_errors(tmp_path):
    with pytest.raises(ValueError, match="cannot open"):
        S.FileSource(str(tmp_path / "nope.cs8"), rate=RATE)
    with pytest.raises(ValueError, match="empty"):
        S.FileSource(write(tmp_path / "e.cs8", b""), rate=RATE)


# ------------------------------------------------------------------------------------------------ backend

def authz(lo, hi=None):
    return Gate(Settings(None)).authorize(lo, hi or lo, {"legislation": True})


def test_backend_arguments_and_bytes(fake):
    log, dump = fake
    src = S.ToneSource(0.0, -6.0, rate=RATE, duration_s=0.5)
    ref = S.ToneSource(0.0, -6.0, rate=RATE, duration_s=0.5)
    ended = []
    tx = HackRfTransmitter("abc123", 0, "HackRF One", realtime=False, on_end=lambda r, e: ended.append((r, e)))
    tx.start(src, 868.3e6, 20, True, authz(868.3e6))
    assert tx.on_air or ended
    for _ in range(100):
        if ended:
            break
        time.sleep(0.05)
    assert ended == [("finished", None)] and not tx.on_air
    a = args_of(log)[0]
    assert a[:3] == ["-t", "-", "-f"] and opt(a, "-f") == "868300000" and opt(a, "-s") == "2000000"
    assert opt(a, "-x") == "20" and opt(a, "-a") == "1" and opt(a, "-d") == "abc123" and "-r" not in a
    assert dump.read_bytes() == b"".join(ref.read(100_000) for _ in range(10))      # the tool received exactly the samples


def test_backend_missing_radio_and_missing_tool(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_FAIL", "1")
    tx = HackRfTransmitter("", 0)
    with pytest.raises(TxError, match="HACKRF_ERROR_NOT_FOUND.*plugged in"):
        tx.start(S.ToneSource(0, rate=RATE), 100e6, 0, False, authz(100e6))
    assert not tx.on_air
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(TxError, match="hackrf_transfer not found"):
        HackRfTransmitter("", 0).start(S.ToneSource(0, rate=RATE), 100e6, 0, False, authz(100e6))


def test_backend_stop_works_at_any_time_and_gain_is_checked(fake):
    tx = HackRfTransmitter("", 0)
    with pytest.raises(TxError, match="TX gain"):
        tx.start(S.ToneSource(0, rate=RATE), 100e6, 48, False, authz(100e6))
    tx.stop()                                                        # nothing running: harmless
    tx.start(S.ToneSource(0, rate=RATE), 100e6, 0, False, authz(100e6))
    assert tx.on_air
    time.sleep(0.3)
    t0 = time.monotonic()
    tx.stop()
    tx.stop()
    assert not tx.on_air and tx.reason == "stopped" and time.monotonic() - t0 < 3
    assert fake[1].stat().st_size > 0
    with pytest.raises(TxError, match="already"):                    # a second start while on air is refused
        tx.start(S.ToneSource(0, rate=RATE), 100e6, 0, False, authz(100e6))
        tx.start(S.ToneSource(0, rate=RATE), 100e6, 0, False, authz(100e6))
    tx.stop()


def test_demo_transmitter_records_without_sending():
    tx = DemoTransmitter(realtime=False)
    tx.start(S.ToneSource(100_000.0, -6.0, rate=RATE, duration_s=0.2), 868.3e6, 0, False, authz(868.3e6 + 100e3, 868.3e6 + 100e3))
    for _ in range(100):
        if not tx.on_air:
            break
        time.sleep(0.02)
    assert tx.record["bytes"] == 800_000 and abs(tx.record["peak_offset_hz"] - 100_000) < 100 and tx.reason == "finished"


# ------------------------------------------------------------------------------------------------ log

def test_log_is_append_only_and_exports_csv(tmp_path):
    lg = TxLog(tmp_path / "t.jsonl")
    i = lg.start(868.3e6, "tone", {"tx_gain": 0}, "hackrf0", t=1000.0)
    lg.stop(i, "stopped by user", None, t=1012.5)
    j = lg.start(145.5e6, "carrier", {}, "hackrf0", t=2000.0)            # never stopped: the server died
    before = (tmp_path / "t.jsonl").read_text()
    lg2 = TxLog(tmp_path / "t.jsonl")
    rows = lg2.rows()
    assert [r["id"] for r in rows] == [1, 2] and rows[0]["duration_s"] == 12.5 and "unknown" in rows[1]["stop_reason"]
    assert lg2.start(1e6, "x", {}, "d") == 3
    assert (tmp_path / "t.jsonl").read_text().startswith(before)           # old lines untouched
    out = list(csv.DictReader(io.StringIO(lg2.csv())))
    assert out[0]["frequency_hz"] == "868300000.0" and out[0]["function"] == "tone" and json.loads(out[0]["parameters"]) == {"tx_gain": 0}
    assert out[0]["stop_reason"] == "stopped by user" and out[0]["duration_s"] == "12.5"


# ------------------------------------------------------------------------------------------------ app / API

def make_manager(n=1):
    slots = [Slot(f"hackrf{i}", "hackrf", f"HackRF One #{i}", lambda: None, index=i, serial=f"S{i}") for i in range(n)]
    return DeviceManager(slots=slots)


class Other:
    id, title, device_pref = "fm", "FM", None

    def __init__(self):
        self.deactivated = 0

    async def deactivate(self):
        self.deactivated += 1


class Env:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    def _build(self, tmp_path):
        self.mgr = make_manager()
        self.app = TxApp(self.mgr, data_dir=tmp_path / "tx", realtime=True)
        self.client = TestClient(TestServer(self.app.subapp()))

    async def __aenter__(self):
        self._build(self.tmp_path)
        await self.client.start_server()
        return self.app, self.mgr, self.client

    async def __aexit__(self, *exc):
        await self.app.shutdown()
        await self.client.close()


@pytest.fixture
def env(fake, tmp_path):
    return Env(tmp_path)


def atest(fn):
    """Run an async test on its own event loop (no pytest-asyncio here); an ``env`` argument is entered and passed as a tuple."""
    import functools
    import inspect
    names = [n for n in inspect.signature(fn).parameters]

    @functools.wraps(fn)
    def wrapper(**kw):
        async def main():
            e = kw.get("env")
            if isinstance(e, Env):
                async with e as t:
                    kw["env"] = t
                    await fn(**kw)
            else:
                await fn(**kw)
        asyncio.run(asyncio.wait_for(main(), 40))
    wrapper.__signature__ = inspect.Signature([inspect.Parameter(n, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                                               for n in names])
    return wrapper


async def post(client, path, body):
    r = await client.post(path, json=body)
    return r.status, await r.json()


TONE = {"function": "tone", "freq_hz": 868.3e6, "offset_hz": 100000, "ack": {"legislation": True}}


@atest
async def test_nothing_transmits_on_load(env, fake):
    app, mgr, client = env
    st = await (await client.get("/api/status")).json()
    assert st["running"] is False and st["tx"] is None and st["tool"] and [s["state"] for s in st["slots"]] == ["free"]
    assert (await client.get("/")).status == 200
    assert args_of(fake[0]) == [] and (await (await client.get("/api/log")).json())["transmissions"] == []
    await app.activate()
    assert args_of(fake[0]) == [] and not mgr.holds(app)


@atest
async def test_start_rejected_without_confirmation(env, fake):
    app, mgr, client = env
    s, b = await post(client, "/api/start", {"function": "tone", "freq_hz": 868.3e6})
    assert s == 403 and b["missing"] == ["legislation"] and b["gate"]["required"] == ["legislation"]
    s, b = await post(client, "/api/start", {"function": "carrier", "freq_hz": 145.5e6})
    assert s == 403 and b["missing"] == ["licence"]
    s, b = await post(client, "/api/start", {"function": "file", "preset": "gnss_l1", "file": "/nonexistent.cs8"})
    assert s == 400
    assert args_of(fake[0]) == [] and not mgr.holds(app)


@atest
async def test_full_cycle_lease_log_csv(env, fake):
    app, mgr, client = env
    s, b = await post(client, "/api/start", {**TONE, "tx_gain": 12, "level_dbfs": -10})
    assert s == 200 and b["running"] and b["tx"]["function"] == "tone" and b["tx"]["device"] == "hackrf0"
    a = args_of(fake[0])[0]
    assert opt(a, "-x") == "12" and opt(a, "-a") == "0" and opt(a, "-f") == "868300000" and opt(a, "-d") == "S0"
    assert mgr.slot("hackrf0").lease.app is app
    st = await (await client.get("/api/status")).json()
    assert st["slots"][0]["state"] == "mine" and st["session_bands"] == ["SRD 868 MHz"]
    s, b = await post(client, "/api/start", TONE)
    assert s == 409 and "already" in b["error"]
    await asyncio.sleep(0.3)
    s, b = await post(client, "/api/stop", {})
    assert s == 200 and b["running"] is False and b["last"]["reason"] == "stopped by user"
    assert mgr.slot("hackrf0").lease is None
    s, b = await post(client, "/api/stop", {})                          # stop is idempotent
    assert s == 200
    rows = (await (await client.get("/api/log")).json())["transmissions"]
    assert len(rows) == 1 and rows[0]["frequency_hz"] == 868.3e6 and rows[0]["parameters"]["offset_hz"] == 100000 \
        and rows[0]["stop_reason"] == "stopped by user" and rows[0]["duration_s"] is not None
    text = await (await client.get("/api/log.csv")).text()
    assert text.splitlines()[0].startswith("id,start,stop") and "tone" in text
    assert fake[1].stat().st_size > 0


@atest
async def test_licence_flag_opens_amateur_band(env, fake):
    app, mgr, client = env
    body = {"function": "carrier", "freq_hz": 145.5e6, "duration_s": 0.2}
    assert (await post(client, "/api/start", body))[0] == 403
    s, b = await post(client, "/api/settings", {"licence": True, "callsign": "ea4xyz"})
    assert s == 200 and b["licence"] is True and b["callsign"] == "EA4XYZ"
    assert (await post(client, "/api/settings", {"licence": "yes"}))[0] == 400
    s, b = await post(client, "/api/start", body)
    assert s == 200
    assert Settings(app.data_dir / "settings.json").licence


@atest
async def test_gnss_preset_through_the_file_player(env, fake, tmp_path):
    app, mgr, client = env
    p = tmp_path / "gpssim.bin"
    p.write_bytes(np.zeros(2 * 100000, np.int8).tobytes())
    body = {"function": "file", "preset": "gnss_l1", "file": str(p), "ack": {"legislation": True}}
    s, b = await post(client, "/api/start", body)
    assert s == 403 and b["missing"] == ["gnss_conducted"] and any("protected band" in w for w in b["gate"]["warnings"])
    s, b = await post(client, "/api/start", {**body, "ack": {"legislation": True, "gnss_conducted": True}})
    assert s == 200 and b["tx"]["params"]["preset"] == "gnss_l1" and b["tx"]["params"]["loop"] is True
    a = args_of(fake[0])[0]
    assert opt(a, "-f") == "1575420000" and opt(a, "-s") == "2600000" and opt(a, "-x") == "0" and opt(a, "-a") == "0"
    await asyncio.sleep(0.4)                                            # loops: more data than the file holds
    await post(client, "/api/stop", {})
    assert fake[1].stat().st_size > 200000


@atest
async def test_busy_slot_needs_take_over_and_other_app_is_preempted(env, fake):
    app, mgr, client = env
    other = Other()
    await mgr.acquire(other, device="hackrf0")
    s, b = await post(client, "/api/start", TONE)
    assert s == 409 and b["busy"] == "hackrf0" and "FM" in b["error"]
    assert mgr.slot("hackrf0").lease.app is other and args_of(fake[0]) == []
    s, b = await post(client, "/api/start", {**TONE, "take_over": True})
    assert s == 200 and other.deactivated == 1 and mgr.slot("hackrf0").lease.app is app


@atest
async def test_exclusive_lease_revocation_stops_transmitting(env, fake):
    app, mgr, client = env
    assert (await post(client, "/api/start", TONE))[0] == 200
    other = Other()
    await mgr.acquire(other, device="hackrf0")                          # another app takes the radio: TX must stop first
    assert app.status()["running"] is False and mgr.slot("hackrf0").lease.app is other
    rows = (await (await client.get("/api/log")).json())["transmissions"]
    assert "revoked" in rows[0]["stop_reason"] or "taken" in rows[0]["stop_reason"]


@atest
async def test_deactivate_stops_and_releases(env, fake):
    app, mgr, client = env
    assert (await post(client, "/api/start", TONE))[0] == 200
    await app.deactivate()
    await app.deactivate()
    assert not app.status()["running"] and mgr.slot("hackrf0").lease is None
    assert (await (await client.get("/api/log")).json())["transmissions"][0]["stop_reason"].startswith("app deactivated")


@atest
async def test_transmission_that_ends_releases_the_radio(env, fake):
    app, mgr, client = env
    app.realtime = False
    assert (await post(client, "/api/start", {**TONE, "duration_s": 0.2}))[0] == 200
    for _ in range(100):
        if not app.status()["running"]:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.05)
    st = app.status()
    assert not st["running"] and st["last"]["reason"] == "finished" and mgr.slot("hackrf0").lease is None
    assert (await (await client.get("/api/log")).json())["transmissions"][0]["stop_reason"] == "finished"


@atest
async def test_radio_failure_is_a_clear_error_and_leaves_no_lease(env, fake, monkeypatch):
    app, mgr, client = env
    monkeypatch.setenv("FAKE_FAIL", "1")
    s, b = await post(client, "/api/start", TONE)
    assert s == 503 and "HACKRF_ERROR_NOT_FOUND" in b["error"]
    assert mgr.slot("hackrf0").lease is None and (await (await client.get("/api/log")).json())["transmissions"] == []


@atest
async def test_no_hackrf_says_so(fake, tmp_path):
    mgr = DeviceManager(slots=[Slot("rtl0", "rtl", "RTL-SDR #0", lambda: None, index=0)])
    app = TxApp(mgr, data_dir=tmp_path / "tx")
    client = TestClient(TestServer(app.subapp()))
    await client.start_server()
    try:
        st = await (await client.get("/api/status")).json()
        assert st["slots"] == []
        s, b = await post(client, "/api/start", TONE)
        assert s == 409 and "no HackRF" in b["error"]
        s, b = await post(client, "/api/start", {**TONE, "device": "rtl0"})
        assert s == 400
    finally:
        await client.close()


@atest
async def test_api_validation(env):
    app, mgr, client = env
    for bad in ({"function": "jam", "freq_hz": 100e6}, {"function": "tone"}, {"function": "tone", "freq_hz": "abc"},
                {"function": "tone", "freq_hz": 100e6, "tx_gain": 48}, {"function": "tone", "freq_hz": 100e6, "tx_gain": -1},
                {"function": "tone", "freq_hz": 7e9}, {"function": "tone", "freq_hz": 100e6, "amp": 1},
                {"function": "tone", "freq_hz": 100e6, "level_dbfs": 3}, {"function": "tone", "freq_hz": 100e6, "offset_hz": 5e6},
                {"function": "sweep", "freq_hz": 100e6, "start_hz": 1, "stop_hz": 1}, {"function": "file", "freq_hz": 100e6},
                {"function": "file", "freq_hz": 100e6, "file": "ghost.cs8"}, {"function": "tone", "freq_hz": 100e6, "preset": "gnss_l1"},
                {"function": "fm", "freq_hz": 100e6, "deviation_hz": 0}, {"function": "tone", "freq_hz": 100e6, "duration_s": 0}):
        s, b = await post(client, "/api/start", {**bad, "ack": {"legislation": True}})
        assert s == 400 and b["error"], bad
    r = await client.post("/api/start", data=b"not json")
    assert r.status == 400
    assert not mgr.holds(app)


@atest
async def test_gate_endpoint_previews_requirements(env):
    app, mgr, client = env
    s, b = await post(client, "/api/gate", {"function": "carrier", "freq_hz": 1575.42e6})
    assert s == 200 and set(b["missing"]) == {"legislation", "gnss_conducted"} and b["gnss"]
    s, b = await post(client, "/api/gate", {"function": "carrier", "freq_hz": 144.8e6})
    assert b["amateur"] == "2 m" and b["missing"] == ["licence"]


@atest
async def test_upload_play_delete(env, fake):
    app, mgr, client = env
    fd = FormData()
    fd.add_field("file", np.ones(2 * 50000, np.int8).tobytes(), filename="../../evil name.cs8")
    r = await client.post("/api/files", data=fd)
    b = await r.json()
    assert r.status == 200 and b["name"] == "evil_name.cs8" and (app.iq_dir / "evil_name.cs8").is_file()
    fd = FormData(); fd.add_field("file", b"x", filename="notes.txt")
    assert (await client.post("/api/files", data=fd)).status == 400
    files = (await (await client.get("/api/files")).json())["files"]
    assert [f["name"] for f in files] == ["evil_name.cs8"]
    s, b = await post(client, "/api/start", {"function": "file", "freq_hz": 868.3e6, "file": "evil_name.cs8", "sample_rate": 2_000_000,
                                             "ack": {"legislation": True}})
    assert s == 200 and b["tx"]["params"]["format"] == "cs8"
    assert (await client.delete("/api/files/evil_name.cs8")).status in (200, 409)
    await post(client, "/api/stop", {})
    r = await client.delete("/api/files/evil_name.cs8")
    assert r.status in (200, 404)
    assert not (app.iq_dir / "evil_name.cs8").exists()


@atest
async def test_demo_mode_uses_the_harmless_transmitter(tmp_path, fake):
    mgr = DeviceManager.demo(1)
    app = TxApp(mgr, demo=True, data_dir=tmp_path / "tx")
    client = TestClient(TestServer(app.subapp()))
    await client.start_server()
    try:
        s, b = await post(client, "/api/start", {**TONE, "offset_hz": 50000})
        assert s == 200 and b["tx"]["demo"] is True and mgr.slot("demo0").lease.app is app
        await asyncio.sleep(0.6)
        rec = (await (await client.get("/api/status")).json())["tx"]["record"]
        assert rec["bytes"] > 0 and abs(rec["peak_offset_hz"] - 50000) < 500
        await post(client, "/api/stop", {})
        assert args_of(fake[0]) == []                                   # no tool was run
    finally:
        await app.shutdown()
        await client.close()


def test_make_apps_registers_tx_and_cli_choice():
    from websdr.cli import build_parser, make_apps
    mgr = DeviceManager.demo(1)
    assert "tx" in [a.id for a in make_apps(mgr, True)]
    assert build_parser().parse_args(["--open-app", "tx"]).open_app == "tx"
