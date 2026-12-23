"""Several apps on one receiver, remote receivers, combined FM and SoapySDR, through the pool (no hardware)."""
import asyncio
import socket
import struct
import sys
import threading
import time
import types

import numpy as np
import pytest

from websdr.apps.aprs.app import AprsApp
from websdr.apps.fm.app import FmApp
from websdr.apps.ism.app import IsmApp
from websdr.apps.sweep.app import SweepApp
from websdr.device import DeviceError, DeviceManager, TuningRefused, parse_address
from websdr.server import create_shell
from websdr.settings import Settings


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 50))


class Radio:
    """App that only declares what it needs."""
    protected, device_pref, _idle = False, None, None

    def __init__(self, m, name, center, rate=1_024_000, width=100e3, alone=False):
        self.m, self.id, self.title, self.need, self.alone, self.dev = m, name, name.upper(), (center, rate, width), alone, None

    def share_need(self, slot):
        return None if self.alone else self.need

    async def activate(self, **_):
        await self.m.acquire(self, freq_hz=self.need[0])
        self.dev = self.m.new_device()
        await asyncio.get_running_loop().run_in_executor(None, lambda: self.dev.open(self.need[0], self.need[1], None, 0))

    async def deactivate(self):
        d, self.dev = self.dev, None
        if d:
            d.close()
        await self.m.release(self)


def test_sharing_order_and_limits():
    async def go():
        m = DeviceManager.demo(2, sharing=True)
        a, b, c = Radio(m, "a", 145e6), Radio(m, "b", 145.3e6), Radio(m, "c", 145.6e6)
        await a.activate(); await b.activate()
        assert m.holds(a) != m.holds(b)                                        # a free receiver is preferred
        await c.activate()
        assert [len(s.leases) for s in m.slots] == [2, 1]                       # then sharing: nobody lost anything
        assert m.slots[0].info()["owners"] == ["a", "c"] and not m.events
        assert len(c.dev.read(5000)) == 5000
        far = Radio(m, "far", 440e6)
        a.protected = True
        await far.activate()                                                   # does not fit: takes the one that is not protected
        assert m.holds(far) == [m.slots[1]] and not m.holds(b) and len(m.slots[0].leases) == 2
        far.protected = True
        with pytest.raises(DeviceError, match="protected"):
            await Radio(m, "x", 900e6).activate()
        far.protected = a.protected = False
        alone = Radio(m, "alone", 145e6, alone=True)
        alone.device_pref = "demo0"
        await alone.activate()                                                 # exclusive: everybody else leaves
        assert [le.app for le in m.slots[0].leases] == [alone] and a.dev is None and c.dev is None
        assert not m.can_share(c, m.slots[0])
        for x in (alone, far):
            await x.deactivate()
        assert all(not s.leases and (s.tuner is None or s.tuner.raw is None) for s in m.slots)
    run(go())


def test_without_sharing_nothing_changes():
    async def go():
        m = DeviceManager.demo(1)
        a, b = Radio(m, "a", 145e6), Radio(m, "b", 145.3e6)
        await a.activate()
        assert type(a.dev).__name__ == "SyntheticDevice"
        await b.activate()
        assert a.dev is None and m.owner is b
        await b.deactivate()
    run(go())


def test_correction_reaches_the_shared_radio_once():
    async def go():
        m = DeviceManager.demo(1, sharing=True)
        m.slots[0].ppm = 7
        a, b = Radio(m, "a", 145e6), Radio(m, "b", 145.3e6)
        await a.activate(); await b.activate()
        raw = m.slots[0].tuner.raw
        assert raw.ppm == 7
        a.dev.set_ppm(2)
        assert raw.ppm == 9
        m.slots[0].ppm = 1
        b.dev.refresh_ppm()
        assert raw.ppm == 3
        await a.deactivate(); await b.deactivate()
    run(go())


def test_real_apps_share_and_a_refused_tune_changes_nothing():
    async def go():
        m = DeviceManager.demo(1, sharing=True)
        fm, aprs = FmApp(m, rewind_minutes=0), AprsApp(m)
        await fm.activate(center_hz=144.9e6)
        await aprs.activate()
        assert len(m.slots[0].leases) == 2 and fm.status()["running"] and aprs.status()["running"]
        ch, hw = dict(aprs.ch), dict(aprs.hw)
        with pytest.raises(TuningRefused, match="FM Radio"):
            await aprs._channel({"freq_hz": 432.5e6})
        assert aprs.ch == ch and aprs.hw == hw and aprs._chain is not None
        with pytest.raises(TuningRefused, match="APRS"):
            await fm._hardware({"center_hz": 100e6})
        assert fm.hw["center_hz"] == 144.9e6
        await asyncio.sleep(0.4)
        assert fm.status()["running"] and aprs.status()["running"]
        await aprs.deactivate()
        await fm._hardware({"center_hz": 100e6})                                # alone again: free to move
        assert m.slots[0].tuner.raw.center_hz == 100e6
        await fm.deactivate()
        assert not m.slots[0].leases
    run(go())


def test_combined_fm_takes_free_receivers_and_gives_them_back():
    async def go():
        m = DeviceManager.demo(3, sharing=True)
        fm = FmApp(m, rewind_minutes=0)
        await fm.activate(center_hz=100e6)
        await fm._hardware({"sample_rate": 6_000_000})
        assert len(m.holds(fm)) == 3 and len(fm.combined) == 3 and fm.device.sample_rate == 6_000_000
        x = await asyncio.get_running_loop().run_in_executor(None, fm.device.read, 600_000)
        s = np.abs(np.fft.fft(x[100_000:] * np.hanning(500_000)))
        f = 100e6 + np.fft.fftfreq(500_000, 1 / 6e6)
        for st in (97.7e6, 100.1e6, 101.6e6):                                  # one station in each third
            near, off = np.abs(f - st) < 80e3, np.abs(f - st - 400e3) < 80e3
            assert s[near].mean() > 5 * s[off].mean(), st
        lora = Radio(m, "x", 868e6)
        await lora.activate()                                                  # needs a receiver: FM goes back to one
        for _ in range(60):
            await asyncio.sleep(0.05)
            if fm.status()["running"]:
                break
        assert fm.hw["sample_rate"] == 2_400_000 and fm.status()["running"] and len(m.holds(fm)) == 1 and not fm.combined
        with pytest.raises(DeviceError, match="4 free receivers"):
            await fm._hardware({"sample_rate": 8_000_000})
        assert fm.status()["running"] and fm.hw["sample_rate"] == 2_400_000
        await fm.deactivate(); await lora.deactivate()
        assert not any(s.leases for s in m.slots)
    run(go())


# ------------------------------------------------------------------ remote rtl_tcp
class RtlTcpServer(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.s = socket.create_server(("127.0.0.1", 0))
        self.port, self.cmds, self.clients = self.s.getsockname()[1], [], 0

    def run(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            self.clients += 1
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def serve(self, c):
        c.sendall(b"RTL0" + struct.pack(">II", 5, 29))

        def rx():
            try:
                while d := c.recv(5, socket.MSG_WAITALL):
                    self.cmds.append(struct.unpack(">BI", d))
            except (OSError, struct.error):
                pass
        threading.Thread(target=rx, daemon=True).start()
        blk = np.random.default_rng(0).integers(120, 136, 102_400, np.uint8).tobytes()
        try:
            while True:
                c.sendall(blk)
                time.sleep(0.04)
        except OSError:
            pass


def test_address_parsing():
    assert parse_address("sdr.local") == ("sdr.local", 1234) and parse_address("rtl_tcp://10.0.0.2:7373/") == ("10.0.0.2", 7373)
    assert parse_address("[fe80::1]:99") == ("fe80::1", 99)
    for bad in ("", "a b", "host:0", "host:99999", "http://x/", "x;rm"):
        with pytest.raises(ValueError):
            parse_address(bad)


def test_remote_receiver_over_the_api(tmp_path, aiohttp_client=None):
    from aiohttp.test_utils import TestClient, TestServer

    async def go():
        srv = RtlTcpServer(); srv.start()
        st = Settings(tmp_path / "r.json")
        m = DeviceManager.demo(1, sharing=True)
        ism = IsmApp(m)
        async with TestClient(TestServer(create_shell([ism], m, settings=st, instances=0))) as c:
            r = await c.post("/api/devices/remote", json={"add": "no good"})
            assert r.status == 400
            r = await c.post("/api/devices/remote", json={"add": f"127.0.0.1:{srv.port}"})
            d = (await r.json())["devices"]
            assert [x["id"] for x in d] == ["demo0", "net0"] and d[1]["remote"] == f"127.0.0.1:{srv.port}"
            r = await c.post("/api/devices/net0", json={"label": "Attic", "ppm": 3, "antenna": "dipole"})
            assert (await r.json())["devices"][1]["antenna"] == "dipole"
            await c.post("/api/apps/ism/device", json={"device": "net0"})
            r = await c.post("/api/apps/ism/activate", json={})
            assert r.status == 200, await r.text()
            await asyncio.sleep(0.5)
            assert ism.status()["running"] and srv.clients == 1 and (0x05, 3) in srv.cmds and (0x01, 433920000) in srv.cmds
            assert (await c.post("/api/devices/remote", json={"remove": "net0"})).status == 409
            m._merge([])                                                       # a USB rescan does not make it disappear
            assert m.slot("net0").present and not m.slot("demo0").present
            await c.post("/api/apps/ism/deactivate")
            again = Settings(tmp_path / "r.json")
            m2 = DeviceManager.demo(1)
            create_shell([], m2, settings=again)
            assert m2.slot("net0").label == "Attic" and m2.slot("net0").antenna == "dipole"
            r = await c.post("/api/devices/remote", json={"remove": "net0"})
            assert len((await r.json())["devices"]) == 1 and Settings(tmp_path / "r.json").remotes == []
        srv.s.close()
    run(go())


def test_choosing_a_receiver_in_use_shares_it_when_possible():
    from aiohttp.test_utils import TestClient, TestServer

    async def go():
        m = DeviceManager.demo(2, sharing=True)
        fm, aprs, sweep = FmApp(m, rewind_minutes=0), AprsApp(m), SweepApp(m)
        async with TestClient(TestServer(create_shell([fm, aprs, sweep], m, instances=0))) as c:
            await c.post("/api/apps/fm/activate", json={"center_hz": 144.9e6})
            fm.protected = True
            await c.post("/api/apps/aprs/activate", json={})
            assert [len(s.leases) for s in m.slots] == [1, 1]
            r = await c.post("/api/apps/aprs/device", json={"device": "demo0", "swap": True})
            assert r.status == 200 and [len(s.leases) for s in m.slots] == [2, 0]
            d = (await (await c.get("/api/devices")).json())["devices"][0]
            assert d["held_apps"] == ["FM Radio", aprs.title] and d["center_hz"] == 144.9e6 and d["sample_rate"] == 2_400_000
            r = await c.post("/api/apps/sweep/device", json={"device": "demo0", "swap": True})
            assert r.status == 409
    run(go())


# ------------------------------------------------------------------ SoapySDR (module simulated)
class FakeRange:
    def __init__(self, a, b): self.a, self.b = a, b
    def minimum(self): return self.a
    def maximum(self): return self.b


class FakeSoapy:
    def __init__(self, args): self.args, self.rate, self.f, self.n, self.gain, self.auto = args, 0, 0, 0, None, None
    @staticmethod
    def enumerate(): return [{"driver": "rtlsdr", "serial": "1"}, {"driver": "airspy", "label": "Airspy R2", "serial": "A1"}]
    def getSampleRateRange(self, d, c): return [FakeRange(2.5e6, 2.5e6), FakeRange(10e6, 10e6)]
    def setSampleRate(self, d, c, r): self.rate = r
    def getSampleRate(self, d, c): return self.rate
    def setFrequency(self, d, c, f): self.f = f
    def hasGainMode(self, d, c): return True
    def setGainMode(self, d, c, a): self.auto = a
    def getGainRange(self, d, c): return FakeRange(0, 45)
    def setGain(self, d, c, g): self.gain = g
    def setupStream(self, *a): return "st"
    def activateStream(self, s): pass
    def deactivateStream(self, s): pass
    def closeStream(self, s): pass

    def readStream(self, s, bufs, n, timeoutUs=0):
        n = min(n, 30_000)
        bufs[0][:n] = 0.5 * np.exp(2j * np.pi * (100.1e6 - self.f) / self.rate * (self.n + np.arange(n)))
        self.n += n
        return types.SimpleNamespace(ret=n)


def test_soapy_radio_with_fixed_rates(monkeypatch):
    from websdr import backends
    mod = types.ModuleType("SoapySDR")
    mod.Device, mod.SOAPY_SDR_RX, mod.SOAPY_SDR_CF32 = FakeSoapy, 1, "CF32"
    monkeypatch.setitem(sys.modules, "SoapySDR", mod)
    found = backends.list_soapy_devices(["driver=remote,remote=tcp://h"])
    assert [(d["name"], d["args"]) for d in found] == [("Airspy R2", "driver=airspy,serial=A1"),
                                                       ("SoapySDR (driver=remote,remote=tcp://h)", "driver=remote,remote=tcp://h")]
    d = backends.SoapyDevice(found[0]["args"])
    d.open(100e6, 1_024_000, 99.0, 0)
    assert d.hw_rate == 2_500_000 and d._dev.gain == 45 and d._dev.auto is False
    x = d.read(200_000)[20_000:]
    z = x * np.exp(-2j * np.pi * 100e3 * np.arange(len(x)) / 1_024_000)
    assert len(x) == 180_000 and abs(abs(z.mean()) - 0.5) < 1e-3
    with pytest.raises(DeviceError):
        d.set_sample_rate(20_000_000)
    d.close()
    with pytest.raises(DeviceError):
        d.read(10)


def test_without_soapy_there_is_nothing(monkeypatch):
    from websdr import backends
    monkeypatch.setitem(sys.modules, "SoapySDR", None)
    assert backends.list_soapy_devices(["driver=x"]) == [] and not backends.tools_available("soapy")


# ------------------------------------------------------------------ TETRA on a shared dongle, DMR calls in the log
def test_tetra_shares_an_rtl_dongle_and_works_alone_without_sharing(monkeypatch):
    from websdr.apps.tetra import app as tmod
    from websdr.device import Slot, SyntheticDevice

    async def go():
        m = DeviceManager(slots=[Slot("rtl0", "rtl", "RTL", lambda: SyntheticDevice(seed=1), index=0)], sharing=True)
        m.slots[0].ppm = 5
        tetra, fm = tmod.TetraApp(m), FmApp(m, rewind_minutes=0)
        await tetra.activate(freq_mhz=420.1, ppm=1)
        await asyncio.sleep(0.6)
        raw = m.slots[0].tuner.raw
        assert raw.ppm == 6 and raw.sample_rate == 1_800_000 and tetra.worker.error is None
        await fm.activate(center_hz=420.4e6)
        assert len(m.slots[0].leases) == 2 and raw.sample_rate == 2_400_000             # widened for both
        await asyncio.sleep(0.8)
        assert tetra.status()["running"] and tetra.worker.error is None and fm.status()["running"]
        await tetra.deactivate(); await fm.deactivate()
        assert not raw._is_open
        seen = {}

        class Worker:
            error = None
            def __init__(self, hub, **kw): seen.update(kw)
            def start(self): pass
            def stop(self): pass
            def join(self, timeout=None): pass
            def is_alive(self): return True
        monkeypatch.setattr(tmod.tserver, "RadioWorker", Worker)
        m.sharing = False
        await tetra.activate(freq_mhz=420.1, ppm=1)
        assert seen["sdr_device"] is None and seen["ppm"] == 6                          # as always: its own rtl_sdr
        await tetra.deactivate()
    run(go())


def test_dmr_calls_reach_the_scanner_log(tmp_path):
    from websdr.apps.scanner.app import ScannerApp
    from tetra_sdr.web.server import synth_speech

    async def go():
        a = ScannerApp(DeviceManager.demo(1), demo=True, base_dir=tmp_path)
        pcm = np.asarray(synth_speech(3.0, 120.0, 1)).astype(np.int16)
        call = {"slot": 2, "group": True, "dst": 214, "src": 7, "alias": "Base", "cc": 1, "freq_hz": 438.5e6, "t_start": time.time() - 3, "t_end": time.time()}
        a.log_call("dmr", {**call, "encrypted": True}, pcm, 8000)
        a.log_call("dmr", call, pcm[:4000], 8000)
        a.log_call("dmr", call, pcm, 8000)
        for _ in range(80):
            await asyncio.sleep(0.05)
            rows, n = a.store.query({"source": "dmr"})
            if n and rows[0]["stt_status"] == "done":
                break
        assert n == 1 and rows[0]["label"] == "TG 214 · from Base" and rows[0]["text"] and rows[0]["freq_hz"] == 438500000
        assert a.store.abs(rows[0]["path"]).stat().st_size == 44 + 2 * len(pcm)
        await a.shutdown()
    run(go())
