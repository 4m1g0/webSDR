"""Pool: choice by frequency, reservation, protection, stable identity, per-receiver settings, swap, resume and push."""
import asyncio
import json
import threading

import numpy as np
import pytest
from aiohttp.test_utils import TestClient, TestServer

from test_pool import Fake, run
from websdr import device as devmod
from websdr.device import DeviceError, DeviceManager, SdrDevice, Slot
from websdr.server import create_shell
from websdr.settings import Settings


def slot(kind, i, serial=""):
    return Slot(f"{kind}{i}", kind, f"{kind} #{i}", SdrDevice, index=i, serial=serial)


def test_auto_choice_follows_the_frequency():
    async def go():
        m = DeviceManager(slots=[slot("hackrf", 0), slot("pluto", 0), slot("rtl", 0), slot("rtl", 1)])
        m.slot("rtl1").band = (1080e6, 1100e6)                                    # 1090 MHz antenna
        a, b, c, d = (Fake(m, x) for x in "abcd")
        assert (await m.acquire(a, freq_hz=100e6)).id == "rtl0"                  # not the HackRF, not the 1090 antenna
        assert (await m.acquire(b, freq_hz=1090e6)).id == "rtl1"
        assert (await m.acquire(c, freq_hz=2.4e9)).id == "pluto0"                # out of reach of the dongles
        assert (await m.acquire(d, freq_hz=100e6)).id == "hackrf0"
        assert not m.events
    run(go())


def test_busy_receiver_that_can_tune_wins_over_a_free_one_that_cannot():
    async def go():
        m = DeviceManager(slots=[slot("rtl", 0), slot("pluto", 0)])
        a, b = Fake(m, "a"), Fake(m, "b")
        await a.activate()
        assert (await m.acquire(b, freq_hz=100e6)).id == "rtl0" and not a.running
    run(go())


def test_reserved_only_by_hand_and_extra_respects_band():
    async def go():
        m = DeviceManager.demo(3)
        m.slot("demo0").reserved = True
        m.slot("demo1").band = (400e6, 500e6)
        a, b = Fake(m, "a"), Fake(m, "b")
        assert (await m.acquire(a, freq_hz=100e6)).id == "demo2"
        assert await m.acquire_extra(a, 5, None, 88e6, 108e6) == []
        assert [s.id for s in await m.acquire_extra(a, 5, None, 430e6, 440e6)] == ["demo1"]
        assert (await m.acquire(b, device="demo0")).id == "demo0"
    run(go())


def test_protected_app_keeps_its_receiver():
    async def go():
        m = DeviceManager.demo(2)
        a, b, c = Fake(m, "a"), Fake(m, "b"), Fake(m, "c")
        await a.activate()
        await b.activate()
        a.protected = True
        await c.activate()                                                         # a is older, but protected
        assert a.running and not b.running
        assert [(e["from"], e["to"], e["slot"]) for e in m.events] == [("b", "c", "demo1")]
        with pytest.raises(DeviceError, match="protected"):
            await m.acquire(b, device="demo0")
        c.protected = True
        with pytest.raises(DeviceError, match="protected"):
            await m.acquire(b)
        assert a.running and c.running
    run(go())


def test_app_nobody_looks_at_goes_first_and_silently():
    async def go():
        m = DeviceManager.demo(2)
        a, b, c = Fake(m, "a"), Fake(m, "b"), Fake(m, "c")
        await a.activate()
        await b.activate()
        b._idle = object()                                                         # its last browser left
        await c.activate()
        assert a.running and not b.running and not m.events
    run(go())


def test_replugging_keeps_the_identity_of_a_dongle(monkeypatch):
    now = [{"index": 0, "name": "x", "serial": "A"}, {"index": 1, "name": "x", "serial": "B"}]
    monkeypatch.setattr(devmod, "list_rtl_devices", lambda *a, **k: [dict(d) for d in now])
    monkeypatch.setattr(devmod, "_other_slots", lambda *a: [])
    m = DeviceManager.rtl()
    b = m.slot("rtl1")
    now[:] = [{"index": 0, "name": "x", "serial": "B"}]                             # A unplugged: B is index 0 now
    m.rescan()
    assert b.present and b.index == 0 and b.make().device_index == 0 and not m.slot("rtl0").present
    now[:] = [{"index": 0, "name": "x", "serial": "C"}, {"index": 1, "name": "x", "serial": "B"}]
    m.rescan()                                                                      # an unknown dongle does not inherit A's slot
    assert [(s.id, s.serial, s.present, s.index) for s in m.slots] == \
        [("rtl0", "A", False, 0), ("rtl1", "B", True, 1), ("rtl2", "C", True, 0)]


def test_same_serial_falls_back_to_the_index(monkeypatch):
    now = [{"index": i, "name": "x", "serial": "00000001"} for i in (0, 1)]
    monkeypatch.setattr(devmod, "list_rtl_devices", lambda *a, **k: [dict(d) for d in now])
    monkeypatch.setattr(devmod, "_other_slots", lambda *a: [])
    m = DeviceManager.rtl()
    m.rescan()
    assert [(s.id, s.present) for s in m.slots] == [("rtl0", True), ("rtl1", True)] and m.key(m.slots[1]) == "rtl1"


def test_rtl_test_is_asked_only_for_the_list(tmp_path, monkeypatch):
    exe = tmp_path / "rtl_test"
    exe.write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/args\necho "Found 1 device(s):" >&2\n'
                   'echo "  0:  Realtek, RTL2838UHIDIR, SN: 00000042" >&2\nexit 1\n')
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    assert devmod.list_rtl_devices() == [{"index": 0, "name": "Realtek, RTL2838UHIDIR", "serial": "00000042"}]
    assert (tmp_path / "args").read_text().split()[0] == "-d"


def test_receiver_ppm_is_added_and_flow_is_measured():
    class D(SdrDevice):
        def open(self, c, r, gain=None, ppm=0): self.center_hz, self.sample_rate, self.ppm = c, r, ppm
        def set_ppm(self, ppm): self.ppm = ppm
        def read(self, n): return np.zeros(n, np.complex64)

    async def go():
        m = DeviceManager(slots=[Slot("rtl0", "rtl", "x", D, index=0)])
        s = m.slots[0]
        s.ppm = 12
        await m.acquire(Fake(m, "a"))
        d = m.new_device()
        d.open(1e8, 1000, None, 3)
        assert d.ppm == 15
        d.set_ppm(-2)
        assert d.ppm == 10
        s.ppm = 0
        d.refresh_ppm()
        assert d.ppm == -2 and s.info()["center_hz"] == 1e8
        for _ in range(33):
            d.read(50)                                                              # half the samples a 1 kS/s radio should give
            await asyncio.sleep(0.1)
        assert 0.3 < s.info()["flow"] < 0.6
        d.close()
        assert s.info()["center_hz"] is None
    run(go())


async def client(apps, manager, **kw):
    c = TestClient(TestServer(create_shell(apps, manager, **kw)))
    await c.start_server()
    return c


def test_swap_moves_both_apps_and_resume_gives_back():
    async def go():
        m = DeviceManager.demo(2)
        a, b, x = Fake(m, "a"), Fake(m, "b"), Fake(m, "x")
        c = await client([a, b, x], m)
        await c.post("/api/apps/a/activate")
        await c.post("/api/apps/b/activate")
        assert (await c.post("/api/apps/a/device", json={"device": "demo1", "swap": True})).status == 200
        assert a.running and b.running and m.slot("demo1").lease.app is a and m.slot("demo0").lease.app is b
        a.device_pref = b.device_pref = "auto"
        await c.post("/api/apps/x/activate")
        ev = m.events[-1]
        lost = {"a": a, "b": b}[ev["from"]]
        assert not lost.running
        r = await c.post(f"/api/apps/{ev['from']}/resume", json={"device": ev["slot"]})
        assert r.status == 200 and lost.running and not x.running and lost.device_pref == "auto"
        await c.post(f"/api/apps/{ev['from']}/protect", json={"protected": True})
        assert (await c.post("/api/apps/x/device", json={"device": ev["slot"], "swap": True})).status == 409
        await c.close()
    run(go())


def test_choices_survive_a_restart(tmp_path):
    f = tmp_path / "sub" / "receivers.json"

    async def first():
        m = DeviceManager.demo(2)
        c = await client([Fake(m, "fm")], m, settings=Settings(f))
        await c.post("/api/apps/fm/device", json={"device": "demo1"})
        await c.post("/api/apps/fm/protect", json={"protected": True})
        await c.post("/api/apps/fm/instance")
        r = await c.post("/api/devices/demo1", json={"label": "Roof", "ppm": -7, "band": [1e8, 2e8], "reserved": True})
        assert r.status == 200
        for bad in ({"ppm": 999}, {"band": [5, 1]}, {"band": 3}, {"ppm": "x"}, [1]):
            assert (await c.post("/api/devices/demo1", json=bad)).status == 400
        assert (await c.post("/api/devices/nope", json={})).status == 404
        await c.close()

    async def second():
        m = DeviceManager.demo(2)
        a = Fake(m, "fm")
        c = await client([a], m, settings=Settings(f))
        s = m.slot("demo1")
        assert (s.label, s.ppm, s.band, s.reserved) == ("Roof", -7, (1e8, 2e8), True)
        assert a.device_pref == "demo1" and a.protected
        assert [x["id"] for x in await (await c.get("/api/apps")).json()] == ["fm", "fm-2"]
        await c.close()
    run(first())
    run(second())


def test_damaged_settings_file_is_ignored(tmp_path):
    f = tmp_path / "r.json"
    for text in ("{broken", "[]", '{"receivers": 3, "apps": {"a": 1}, "instances": "x"}'):
        f.write_text(text)
        s = Settings(f)
        assert s.receivers == {} and s.apps == {} and s.instances == []


def test_push_socket_sends_changes_only():
    async def go():
        m = DeviceManager.demo(1)
        a = Fake(m, "a")
        c = await client([a], m)
        ws = await c.ws_connect("/api/ws")
        first = json.loads((await ws.receive(timeout=3)).data)
        assert first["type"] == "state" and first["devices"]["free"] == 1 and "status" not in first["apps"][0]
        with pytest.raises(asyncio.TimeoutError):
            await ws.receive(timeout=1.5)                                          # nothing changed: nothing sent
        t = asyncio.get_running_loop().time()
        await c.post("/api/apps/a/activate")
        m2 = json.loads((await ws.receive(timeout=3)).data)
        assert asyncio.get_running_loop().time() - t < 0.5 and m2["devices"]["devices"][0]["owner"] == "a"
        th = threading.Thread(target=m._notify)                                    # rescans notify from a worker thread
        th.start(); th.join()
        await c.close()
    run(go())
