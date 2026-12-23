"""Bias tee: the switch reaches the dongle whatever it is doing, and the page never shows a state that was not applied."""
import asyncio
import json
import os
import sys

import pytest
from aiohttp.test_utils import TestClient, TestServer

from test_sharing_pool import RtlTcpServer
from websdr.apps.ism.app import IsmApp
from websdr.apps.tetra.app import TetraApp
from websdr.device import DeviceManager, RtlTcpDevice, Slot
from websdr.server import create_shell
from websdr.settings import Settings

FAKE = """#!{py}
import json, os, socket, struct, sys, threading, time
a, log = sys.argv[1:], {log!r}
def say(*x):
    with open(log, "a") as f: f.write(json.dumps(x) + "\\n")
if os.path.exists(log + ".busy"): sys.exit("usb_claim_interface error -6")
say("start", a[a.index("-d") + 1], "-T" in a)
s = socket.create_server(("127.0.0.1", int(a[a.index("-p") + 1])))
c, _ = s.accept()
c.sendall(b"RTL0" + struct.pack(">II", 5, 29))
def rx():
    while d := c.recv(5, socket.MSG_WAITALL):
        if d[0] == 0x0e: say("cmd", struct.unpack(">BI", d)[1])
threading.Thread(target=rx, daemon=True).start()
try:
    while True: c.sendall(bytes([127, 128]) * 51200); time.sleep(.04)
except OSError: pass
"""


@pytest.fixture
def rtl(tmp_path, monkeypatch):
    log = tmp_path / "log"
    exe = tmp_path / "bin" / "rtl_tcp"
    exe.parent.mkdir()
    exe.write_text(FAKE.format(py=sys.executable, log=str(log)))
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{exe.parent}{os.pathsep}{os.environ['PATH']}")

    def read():
        return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    read.busy = tmp_path / "log.busy"
    return read


def slots(*serials):
    return [Slot(f"rtl{i}", "rtl", "RTL-SDR", lambda i=i: RtlTcpDevice(i), index=i, serial=s) for i, s in enumerate(serials)]


async def until(f, t=4.0):
    for _ in range(int(t / 0.05)):
        if f():
            return True
        await asyncio.sleep(0.05)
    return False


def shell(apps, m, st=None):
    return TestClient(TestServer(create_shell(apps, m, settings=st or Settings(None), instances=0)))


@pytest.mark.parametrize("sharing", [False, True])
def test_idle_in_use_and_remembered(rtl, tmp_path, sharing):
    async def go():
        f = tmp_path / "r.json"
        m = DeviceManager(slots=slots("77"), sharing=sharing)
        ism = IsmApp(m)
        async with shell([ism], m, Settings(f)) as c:
            async def bias(v):
                r = await c.post("/api/devices/rtl0", json={"bias": v})
                assert r.status == 200, await r.text()
                return (await r.json())["devices"][0]["bias"]
            assert await bias(True) is True and rtl() == [["start", "0", True]]                   # nobody uses it: applied anyway
            assert m.slot("rtl0").lease is None
            assert (await c.post("/api/devices/rtl0", json={"label": "Roof"})).status == 200
            assert Settings(f).receivers["rtl:77"] == {"label": "Roof", "bias": True}
            assert (await c.post("/api/apps/ism/activate", json={})).status == 200
            assert await until(lambda: m.slot("rtl0").live()["center_hz"]) and rtl()[1:] == [["start", "0", True]]
            assert await bias(False) is False and await until(lambda: rtl()[2:] == [["cmd", 0]])  # live, without a restart
            assert await bias(True) and await until(lambda: rtl()[3:] == [["cmd", 1]])
            await c.post("/api/apps/ism/deactivate")
            assert await bias(False) is False and rtl()[4:] == [["start", "0", False]]
            assert "bias" not in Settings(f).receivers["rtl:77"]
            await bias(True)
        m2 = DeviceManager(slots=slots("77"))
        create_shell([], m2, settings=Settings(f), instances=0)
        assert m2.slot("rtl0").bias
    asyncio.run(go())


def test_failures_and_what_is_refused(rtl):
    async def go():
        m = DeviceManager(slots=slots("1") + [Slot("hackrf0", "hackrf", "HackRF", lambda: None)])
        async with shell([], m) as c:
            for slot, bad in (("rtl0", "yes"), ("rtl0", 1), ("rtl0", None), ("hackrf0", True)):
                assert (await c.post(f"/api/devices/{slot}", json={"bias": bad})).status == 400
            rtl.busy.touch()
            r = await c.post("/api/devices/rtl0", json={"bias": True})
            assert r.status == 503 and "not switched" in (await r.json())["error"] and not m.slot("rtl0").bias
            rtl.busy.unlink()
            assert (await c.post("/api/devices/rtl0", json={"bias": True})).status == 200
            rtl.busy.touch()
            assert (await c.post("/api/devices/rtl0", json={"bias": False})).status == 503 and m.slot("rtl0").bias   # there may still be voltage
            assert m.slot("hackrf0").info()["bias"] is None
    asyncio.run(go())


def test_not_remembered_for_dongles_that_cannot_be_told_apart(rtl, tmp_path):
    async def go():
        m = DeviceManager(slots=slots("1", "1"))
        async with shell([], m, Settings(tmp_path / "r.json")) as c:
            assert (await c.post("/api/devices/rtl1", json={"bias": True, "ppm": 4})).status == 200
            assert m.slot("rtl1").bias and not m.slot("rtl0").bias and rtl() == [["start", "1", True]]
        assert Settings(tmp_path / "r.json").receivers == {"rtl1": {"ppm": 4}}
    asyncio.run(go())


def test_remote_receiver():
    async def go():
        srv = RtlTcpServer(); srv.start()
        m = DeviceManager.demo(1)
        s = m.add_remote(f"127.0.0.1:{srv.port}")
        d = m._raw(s); d.open(100e6, 1_024_000); d.close()
        assert await until(lambda: (1, 100_000_000) in srv.cmds) and not [x for x in srv.cmds if x[0] == 0x0E]    # its owner may have used -T
        for v in (True, False):
            assert await m.set_bias(s, v) == [] and await until(lambda: srv.cmds[-2:-1] == [(0x0E, int(v))] or (0x0E, int(v)) in srv.cmds)
        srv.s.close()
    asyncio.run(go())


def test_switched_while_the_receiver_is_opening():
    m = DeviceManager.demo(1)
    s = m.slots[0]
    d = m._raw(s)
    raw = d.set_bias
    make, seen = s.make, []
    e = make()
    opened = e.open
    e.open = lambda *a: (opened(*a), setattr(s, "bias", True))
    e.set_bias = lambda on: (seen.append(on), raw(on))
    m._guard(e, s)
    e.open(100e6, 1_024_000)
    assert seen == [True]
    e.close()


def test_tetra_stops_using_rtl_sdr(rtl, tmp_path):
    exe = tmp_path / "bin" / "rtl_sdr"
    exe.write_text(f"#!{sys.executable}\nimport sys, time\nwhile True: sys.stdout.buffer.write(bytes([127, 128]) * 51200); time.sleep(.03)\n")
    exe.chmod(0o755)

    async def go():
        m = DeviceManager(slots=slots("9"))
        t = TetraApp(m)
        async with shell([t], m) as c:
            r = await c.post("/api/apps/tetra/activate", json={"freq_mhz": 392.5, "demo": False})
            assert r.status == 200, await r.text()
            assert await until(lambda: t.status()["running"]) and rtl() == []
            r = await c.post("/api/devices/rtl0", json={"bias": True})
            assert r.status == 200, await r.text()
            assert await until(lambda: rtl() == [["start", "0", True]]) and t.status()["running"]
            await c.post("/api/apps/tetra/deactivate")
    asyncio.run(go())
