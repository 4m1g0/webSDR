import asyncio
import socket
import struct
import threading
import time

import numpy as np
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from websdr import cli
from websdr.apps.base import SdrApp
from websdr.apps.tetra.app import TetraApp
from websdr.device import DeviceError, DeviceManager, RtlTcpDevice, SyntheticDevice
from websdr.server import create_shell


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


# ------------------------------------------------------------------------------------------- synthetic

def peak_offset(x, fs):
    w = np.hanning(len(x))
    spec = np.abs(np.fft.fftshift(np.fft.fft(x * w))) ** 2
    return (np.argmax(spec) - len(x) // 2) * fs / len(x)


def _dev(center, fs=1_024_000, **kw):
    d = SyntheticDevice(realtime=False, **kw)
    d.open(center, fs)
    return d


def test_synthetic_read_shape_and_level():
    d = _dev(100e6, fs=2_400_000)
    x = d.read(100_000)
    assert x.dtype == np.complex64 and x.shape == (100_000,)
    assert np.abs(x).max() < 1.5


def test_synthetic_station_offsets_and_retune():
    d = _dev(100.0e6)
    assert abs(peak_offset(d.read(1 << 18), d.sample_rate) - 100e3) < 30e3          # 100.1 MHz WFM
    d.retune(93.6e6)                                                                  # 94.0 MHz is now +400 kHz
    d.read(1 << 16)
    assert abs(peak_offset(d.read(1 << 18), d.sample_rate) - 400e3) < 30e3
    d.retune(117.8e6)                                                                 # AM carrier at 118.0 -> +200 kHz
    d.read(1 << 16)
    assert abs(peak_offset(d.read(1 << 18), d.sample_rate) - 200e3) < 2e3
    d.retune(145.3e6)                                                                 # NFM at 145.5 -> +200 kHz
    d.read(1 << 16)
    assert abs(peak_offset(d.read(1 << 18), d.sample_rate) - 200e3) < 8e3


def test_synthetic_only_stations_inside_span():
    d = _dev(120e6)                                   # nothing near 120 MHz except AM 118.0 (outside +-512 kHz)
    x = d.read(1 << 17)
    assert np.sqrt(np.mean(np.abs(x) ** 2)) < 0.02    # just the noise floor


def test_synthetic_realtime_pacing_and_closed():
    d = SyntheticDevice(realtime=True)
    d.open(100e6, 1_024_000)
    t = time.monotonic()
    d.read(51_200)
    d.read(51_200)
    assert time.monotonic() - t >= 0.09
    d.close()
    with pytest.raises(DeviceError):
        d.read(10)


def test_synthetic_phase_continuity_between_blocks():
    a, b = _dev(100e6), _dev(100e6)
    whole = a.read(8192)
    parts = np.concatenate([b.read(3000), b.read(5192)])
    # stations are deterministic functions of time; noise differs per rng draw order only slightly -> compare strong part
    assert np.corrcoef(whole.real, parts.real)[0, 1] > 0.99


# ------------------------------------------------------------------------------------------- rtl_tcp

class FakeRtlTcp(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.commands = []
        self.payload = bytes([255, 0, 127, 128] * 5000)
        self.conn = None

    def run(self):
        self.conn, _ = self.srv.accept()
        self.conn.sendall(b"RTL0" + struct.pack(">II", 5, 29))
        self.conn.sendall(self.payload)
        buf = b""
        try:
            while True:
                d = self.conn.recv(64)
                if not d:
                    return
                buf += d
                while len(buf) >= 5:
                    self.commands.append(struct.unpack(">Bi", buf[:5]) if buf[0] == 0x05 else struct.unpack(">BI", buf[:5]))
                    buf = buf[5:]
        except OSError:
            pass


def wait_for(pred, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_rtl_tcp_protocol():
    fake = FakeRtlTcp()
    fake.start()
    dev = RtlTcpDevice(host="127.0.0.1", port=fake.port)
    dev.open(100.1e6, 2_400_000, gain=None, ppm=-3)
    assert dev.tuner == "R820T"
    x = dev.read(1000)
    assert x.dtype == np.complex64 and len(x) == 1000
    assert abs(x[0] - (1.0 - 1j)) < 0.01 and abs(x[1] - (0.004 + 0.004j)) < 0.02     # (255,0) and (127,128)
    dev.retune(94.0e6)
    dev.set_gain(30.5)
    dev.set_ppm(7)
    dev.set_sample_rate(1_920_000)
    assert wait_for(lambda: len(fake.commands) >= 11)
    cmds = fake.commands
    assert cmds[0] == (0x02, 2_400_000) and (0x05, -3) in cmds and (0x03, 0) in cmds and (0x08, 1) in cmds
    assert (0x01, 100_100_000) in cmds
    tail = cmds[cmds.index((0x01, 100_100_000)) + 1:]
    assert tail == [(0x01, 94_000_000), (0x03, 1), (0x08, 0), (0x04, 305), (0x05, 7), (0x02, 1_920_000)]
    dev.close()
    with pytest.raises(DeviceError):
        dev.read(10)


def test_rtl_tcp_bad_header_and_missing_binary():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve():
        c, _ = srv.accept()
        c.sendall(b"HTTP/1.1 400 x\r\n")
        c.close()
    threading.Thread(target=serve, daemon=True).start()
    dev = RtlTcpDevice(host="127.0.0.1", port=srv.getsockname()[1])
    with pytest.raises(DeviceError):
        dev.open(100e6, 2_400_000)
    with pytest.raises(DeviceError, match="not found"):
        RtlTcpDevice(binary="definitely-not-a-binary-xyz").open(100e6, 2_400_000)


# ------------------------------------------------------------------------------------------- manager

class FakeApp(SdrApp):
    def __init__(self, manager, id, log):
        super().__init__(manager)
        self.id, self.title, self.log, self.running, self.cfg = id, id.upper(), log, False, None
        self.shut = False

    async def activate(self, **cfg):
        if cfg.get("boom"):
            raise RuntimeError("dongle busy")
        if cfg.get("bad"):
            raise ValueError("bad cfg")
        await self.manager.acquire(self)
        self.running, self.cfg = True, cfg
        self.log.append(("activate", self.id))

    async def deactivate(self):
        self.log.append(("deactivate", self.id))
        self.running = False
        await self.manager.release(self)

    def status(self):
        return {"running": self.running}

    async def shutdown(self):
        self.shut = True
        await self.deactivate()

    def subapp(self):
        app = web.Application()

        async def hello(request):
            return web.Response(text=f"hello {self.id}")
        app.router.add_get("/", hello)
        return app


def test_manager_preemption_order():
    async def go():
        log = []
        m = DeviceManager(SyntheticDevice)
        a, b = FakeApp(m, "a", log), FakeApp(m, "b", log)
        await a.activate()
        await a.activate()                      # idempotent: owner is a, nothing deactivated
        assert m.owner is a and log == [("activate", "a"), ("activate", "a")]
        await b.activate()
        assert log[2:] == [("deactivate", "a"), ("activate", "b")] and m.owner is b
        await a.manager.release(a)              # not the owner: ignored
        assert m.owner is b
        await b.deactivate()
        assert m.owner is None
    run(go())


def test_manager_info():
    m = DeviceManager(SyntheticDevice)
    i = m.info()
    assert {k: i[k] for k in ("kind", "name", "owner", "available")} == \
        {"kind": "synthetic", "name": SyntheticDevice.name, "owner": None, "available": True}
    assert len(i["devices"]) == 1
    r = DeviceManager(lambda: RtlTcpDevice())
    info = r.info()
    assert info["kind"] == "rtl" and info["owner"] is None and isinstance(info["available"], bool)


# ------------------------------------------------------------------------------------------- shell

async def shell_client(apps, manager, token=None):
    c = TestClient(TestServer(create_shell(apps, manager, token)))
    await c.start_server()
    return c


def test_shell_api_and_mounting():
    async def go():
        log = []
        m = DeviceManager(SyntheticDevice)
        a, b = FakeApp(m, "a", log), FakeApp(m, "b", log)
        c = await shell_client([a, b], m)
        r = await c.get("/api/apps")
        apps = await r.json()
        assert [x["id"] for x in apps] == ["a", "b"] and not any(x["active"] or x["running"] for x in apps)
        assert apps[0]["title"] == "A" and "status" in apps[0] and "icon" in apps[0] and "description" in apps[0]
        assert (await (await c.get("/a/")).text()) == "hello a"
        assert (await (await c.get("/b/")).text()) == "hello b"
        r = await c.post("/api/apps/a/activate", json={"x": 1})
        assert (await r.json())["active"] is True and a.cfg == {"x": 1}
        await c.post("/api/apps/b/activate")
        apps = {x["id"]: x for x in await (await c.get("/api/apps")).json()}
        assert apps["b"]["active"] and not apps["a"]["active"] and not apps["a"]["running"]
        assert (await (await c.get("/api/device")).json())["owner"] == "b"
        assert (await c.post("/api/apps/zzz/activate")).status == 404
        assert (await c.post("/api/apps/a/activate", json={"bad": 1})).status == 400
        assert (await c.post("/api/apps/a/activate", json={"boom": 1})).status == 503
        r = await c.post("/api/apps/b/deactivate")
        assert (await r.json())["active"] is False
        assert (await (await c.get("/api/device")).json())["owner"] is None
        assert (await c.get("/")).status in (200, 503)
        await c.close()
        assert a.shut and b.shut                              # graceful shutdown hook
    run(go())


def test_shell_token_enforced_once_with_cookie():
    async def go():
        m = DeviceManager(SyntheticDevice)
        a = FakeApp(m, "a", [])
        c = await shell_client([a], m, token="s3cret")
        assert (await c.get("/api/apps")).status == 401
        assert (await c.get("/a/")).status == 401
        assert (await c.get("/api/apps?token=wrong")).status == 401
        r = await c.get("/?token=s3cret")
        assert r.status in (200, 503) and "tetra_token" in r.cookies
        assert (await c.get("/api/apps")).status == 200        # cookie now carries auth
        assert (await (await c.get("/a/")).text()) == "hello a"
        await c.close()
    run(go())


# ------------------------------------------------------------------------------------------- TETRA app

def test_tetra_app_start_stop_demo():
    async def go():
        m = DeviceManager(lambda: SyntheticDevice(realtime=False))
        t = TetraApp(m)
        other = FakeApp(m, "other", [])
        c = await shell_client([t, other], m)
        st = await (await c.get("/tetra/api/status")).json()
        assert st["running"] is False and st["freq_mhz"] is None
        ws = await c.ws_connect("/tetra/ws")                 # works with nothing running
        msg = await asyncio.wait_for(ws.receive_json(), 5)
        assert msg["type"] == "state"
        await ws.close()
        assert (await c.post("/tetra/api/start", json={"freq_mhz": 5, "demo": False})).status == 400
        r = await c.post("/tetra/api/start", json={"demo": True})
        st = await r.json()
        assert st["running"] is True and st["source"] == "demo"
        assert m.owner is t
        apps = {x["id"]: x for x in await (await c.get("/api/apps")).json()}
        assert apps["tetra"]["active"] and apps["tetra"]["running"]
        assert (await (await c.get("/tetra/api/state")).json())["channels"] is not None
        await c.post("/api/apps/other/activate")             # preemption stops the TETRA worker
        assert m.owner.id == "other"
        assert (await (await c.get("/tetra/api/status")).json())["running"] is False
        assert t.worker is None
        await c.post("/tetra/api/start", json={"demo": True})
        r = await c.post("/tetra/api/stop")
        assert (await r.json())["running"] is False and m.owner is None
        await c.close()
    run(go())


def test_cli_parser_defaults():
    a = cli.build_parser().parse_args(["--demo", "--port", "8791", "--open-app", "fm"])
    assert a.demo and a.port == 8791 and a.open_app == "fm" and a.host == "127.0.0.1"
    a = cli.build_parser().parse_args(["serve", "--host", "0.0.0.0", "-d", "1"])
    assert a.host == "0.0.0.0" and a.devices == "1" and cli.parse_indices(a.devices) == [1]
    a = cli.build_parser().parse_args(["--demo-devices", "3", "--devices", "0,2", "--no-scan"])
    assert a.demo_devices == 3 and cli.parse_indices(a.devices) == [0, 2] and a.no_scan
    assert cli.parse_indices(None) is None
