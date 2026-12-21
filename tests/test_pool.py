"""Receiver pool (DeviceManager slots/leases) and the shell API on top of it, with demo receivers only."""
import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from websdr import cli
from websdr.apps.base import SdrApp
from websdr.apps.tetra.app import TetraApp
from websdr.device import DeviceError, DeviceManager
from websdr.server import create_shell


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


class Fake(SdrApp):
    def __init__(self, manager, id="f", log=None, **opts):
        super().__init__(manager, **opts)
        self.id, self.title = id, id.upper()
        self.log = log if log is not None else []
        self.running = False
        self.activations = 0
        self.revoked = []

    def make_instance(self, n):
        inst = Fake(self.manager, f"{self.id}-{n}", self.log)
        inst.base_id, inst.instance_no, inst.title, inst.device_pref = self.id, n, f"{self.title} #{n}", "auto"
        return inst

    async def activate(self, **cfg):
        await self.manager.acquire(self)
        self.running = True
        self.activations += 1
        self.log.append(("activate", self.id))

    async def deactivate(self):
        self.log.append(("deactivate", self.id))
        self.running = False
        await self.manager.release(self)

    def status(self):
        return {"running": self.running}

    def subapp(self):
        a = web.Application()

        async def hello(request):
            return web.Response(text=f"hello {self.id}")
        a.router.add_get("/", hello)
        return a


# ------------------------------------------------------------------------------------------- pool semantics

def test_free_slot_preferred_and_idempotent():
    async def go():
        m = DeviceManager.demo(3)
        a, b = Fake(m, "a"), Fake(m, "b")
        s1 = await m.acquire(a)
        s2 = await m.acquire(b)
        assert s1.id == "demo0" and s2.id == "demo1" and m.new_device().slot_id == "demo1"
        assert await m.acquire(a) is s1 and len(m.holds(a)) == 1          # idempotent
        assert [s.id for s in m.free_slots()] == ["demo2"]
        assert not any(x.log for x in (a, b))                              # nobody was preempted
    run(go())


def test_pref_slot_preempts_and_unknown_pref_fails():
    async def go():
        m = DeviceManager.demo(2)
        a, b = Fake(m, "a"), Fake(m, "b")
        await a.activate()
        b.device_pref = "demo0"
        await b.activate()                                                 # demo0 is a's: a is deactivated
        assert a.log[-1] == ("deactivate", "a") and m.slot("demo0").lease.app is b
        c = Fake(m, "c")
        c.device_pref = "demo9"
        with pytest.raises(DeviceError):
            await m.acquire(c)
        c.device_pref = "auto"
        s = await m.acquire(c)
        assert s.id == "demo1"
    run(go())


def test_elastic_revoked_before_primary_and_extra_never_preempts():
    async def go():
        m = DeviceManager.demo(3)
        sweep, a, b = Fake(m, "sweep"), Fake(m, "a"), Fake(m, "b")
        revoked = []

        async def on_revoke(slot):
            revoked.append(slot.id)
            await m.release(sweep, slot)

        prim = await m.acquire(sweep)                                      # demo0 primary
        got = await m.acquire_extra(sweep, 5, on_revoke)                   # demo1, demo2 elastic
        assert [s.id for s in got] == ["demo1", "demo2"] and prim.id == "demo0"
        assert await m.acquire_extra(a, 3, None) == []                     # nothing free: never preempts
        await a.activate()                                                 # preempts an elastic lease
        assert revoked == ["demo1"] and m.slot("demo1").lease.app is a
        await b.activate()
        assert revoked == ["demo1", "demo2"] and not any(e[0] == "deactivate" for e in sweep.log)
        c = Fake(m, "c")
        await c.activate()                                                 # no elastic left: oldest primary goes
        assert sweep.log[-1] == ("deactivate", "sweep") and m.slot("demo0").lease.app is c
        assert {s.lease.app.id for s in m.slots} == {"a", "b", "c"}
    run(go())


def test_release_one_all_and_idempotent():
    async def go():
        m = DeviceManager.demo(3)
        a = Fake(m, "a")
        await m.acquire(a)
        await m.acquire_extra(a, 2, lambda s: None)
        assert len(m.holds(a)) == 3
        await m.release(a, m.slot("demo1"))
        assert [s.id for s in m.holds(a)] == ["demo0", "demo2"]
        await m.release(a, m.slot("demo1"))                                # already released
        await m.release(a)
        await m.release(a)
        assert m.holds(a) == [] and len(m.free_slots()) == 3 and m.owner is None
    run(go())


def test_listeners_notified_and_info_devices():
    async def go():
        m = DeviceManager.demo(2)
        hits = []
        m.listeners.append(lambda: hits.append(1))
        a = Fake(m, "a")
        await a.activate()
        await a.deactivate()
        assert len(hits) == 2
        i = m.info()
        assert [d["id"] for d in i["devices"]] == ["demo0", "demo1"] and i["name"] == "2 receptores"
    run(go())


def test_demo_devices_have_different_noise_seeds_and_install():
    installed = []
    m = DeviceManager.demo(2, installed.append)
    d0, d1 = m.new_device(m.slot("demo0")), m.new_device(m.slot("demo1"))
    assert len(installed) == 2 and d0 is not d1 and d0._rng.integers(1 << 30) != d1._rng.integers(1 << 30)


# ------------------------------------------------------------------------------------------- CLI

def test_cli_demo_devices_builds_manager(monkeypatch):
    seen = {}

    def fake_run_app(shell, **kw):
        seen["shell"] = shell

    monkeypatch.setattr(cli.web, "run_app", fake_run_app)
    monkeypatch.setattr(cli, "make_apps", lambda manager, demo: [Fake(manager, "x")])
    assert cli.main(["--demo-devices", "3", "--port", "1"]) == 0
    from websdr.server import MANAGER_KEY
    m = seen["shell"][MANAGER_KEY]
    assert [s.id for s in m.slots] == ["demo0", "demo1", "demo2"]


def test_cli_rtl_indices_without_scan(monkeypatch):
    seen = {}
    monkeypatch.setattr(cli.web, "run_app", lambda shell, **kw: seen.update(shell=shell))
    monkeypatch.setattr(cli, "make_apps", lambda manager, demo: [])
    monkeypatch.setattr("websdr.device.list_rtl_devices", lambda *a, **k: pytest.fail("scan not expected"))
    assert cli.main(["--devices", "0,2", "--no-scan"]) == 0
    from websdr.server import MANAGER_KEY
    assert [s.id for s in seen["shell"][MANAGER_KEY].slots] == ["rtl0", "rtl2"]


# ------------------------------------------------------------------------------------------- shell API

async def client(apps, manager, **kw):
    c = TestClient(TestServer(create_shell(apps, manager, **kw)))
    await c.start_server()
    return c


def test_api_devices_and_rescan_and_duplicate_serial():
    async def go():
        m = DeviceManager.demo(2)
        c = await client([Fake(m, "a")], m)
        d = await (await c.get("/api/devices")).json()
        assert d["duplicate_serial"] is False and [x["state"] for x in d["devices"]] == ["free", "free"]
        assert (await (await c.get("/api/device")).json())["devices"][0]["id"] == "demo0"
        d = await (await c.post("/api/devices/rescan")).json()           # no-op for demo
        assert len(d["devices"]) == 2
        for s in m.slots:                                                 # same serial on two dongles
            s.kind, s.serial = "rtl", "00000001"
        d = await (await c.get("/api/devices")).json()
        assert d["duplicate_serial"] and all(x["duplicate_serial"] for x in d["devices"])
        await c.close()
    run(go())


def test_two_apps_run_concurrently_on_two_devices():
    async def go():
        m = DeviceManager.demo(2)
        a, b = Fake(m, "a"), Fake(m, "b")
        c = await client([a, b], m)
        await c.post("/api/apps/a/activate")
        await c.post("/api/apps/b/activate")
        apps = {x["id"]: x for x in await (await c.get("/api/apps")).json()}
        assert apps["a"]["running"] and apps["b"]["running"]
        assert apps["a"]["active"] and apps["b"]["active"]
        assert apps["a"]["device"] == ["demo0"] and apps["b"]["device"] == ["demo1"]
        assert apps["a"]["device_pref"] == "auto"
        devs = (await (await c.get("/api/devices")).json())["devices"]
        assert [(d["owner"], d["role"]) for d in devs] == [("a", "primary"), ("b", "primary")]
        await c.post("/api/apps/a/deactivate")
        apps = {x["id"]: x for x in await (await c.get("/api/apps")).json()}
        assert not apps["a"]["active"] and apps["a"]["device"] == [] and apps["b"]["active"]
        await c.close()
    run(go())


def test_set_device_pref_restarts_running_app():
    async def go():
        m = DeviceManager.demo(2)
        a = Fake(m, "a")
        c = await client([a], m)
        await c.post("/api/apps/a/activate", json={"x": 1})
        r = await c.post("/api/apps/a/device", json={"device": "demo1"})
        e = await r.json()
        assert r.status == 200 and e["device"] == ["demo1"] and e["device_pref"] == "demo1" and a.activations == 2
        assert m.slot("demo0").lease is None
        assert (await c.post("/api/apps/a/device", json={"device": "nope"})).status == 400
        assert (await c.post("/api/apps/zzz/device", json={"device": "auto"})).status == 404
        await c.post("/api/apps/a/deactivate")
        r = await c.post("/api/apps/a/device", json={"device": "auto"})   # not running: only the preference changes
        assert (await r.json())["device_pref"] == "auto" and a.activations == 2
        await c.close()
    run(go())


def test_instances_create_use_other_device_and_remove():
    async def go():
        m = DeviceManager.demo(2)
        a = Fake(m, "fm")
        c = await client([a], m)
        apps = await (await c.get("/api/apps")).json()
        assert [x["id"] for x in apps] == ["fm"] and apps[0]["can_instance"] is True      # dormant ones hidden
        assert (await (await c.get("/fm-2/")).text()) == "hello fm-2"                     # but already mounted
        assert (await (await c.get("/fm-4/")).text()) == "hello fm-4"
        assert (await c.get("/fm-5/")).status == 404
        r = await c.post("/api/apps/fm/instance")
        e = await r.json()
        assert e["id"] == "fm-2" and e["title"] == "FM #2" and e["instance"] and e["base"] == "fm" and e["device_pref"] == "auto"
        assert (await (await c.post("/api/apps/fm/instance", json={"id": "fm-3"})).json())["id"] == "fm-3"
        assert [x["id"] for x in await (await c.get("/api/apps")).json()] == ["fm", "fm-2", "fm-3"]
        await c.post("/api/apps/fm/activate")
        await c.post("/api/apps/fm-2/activate")
        apps = {x["id"]: x for x in await (await c.get("/api/apps")).json()}
        assert apps["fm"]["device"] == ["demo0"] and apps["fm-2"]["device"] == ["demo1"]
        r = await c.post("/api/apps/fm/instance", json={"remove": "fm-2"})
        assert (await r.json()) == {"removed": "fm-2"} and m.slot("demo1").lease is None     # its receiver was freed
        assert [x["id"] for x in await (await c.get("/api/apps")).json()] == ["fm", "fm-3"]
        assert (await c.post("/api/apps/fm/instance", json={"remove": "fm-2"})).status == 404
        assert (await c.post("/api/apps/fm/instance", json={"id": "fm-9"})).status == 404
        assert (await c.post("/api/apps/fm/instance")).status == 200          # fm-2 again
        assert (await c.post("/api/apps/fm/instance")).status == 200          # fm-4
        assert (await c.post("/api/apps/fm/instance")).status == 409          # limit (3 extra)
        await c.close()
    run(go())


def test_apps_that_cannot_be_cloned_have_no_instances():
    class NoClone(Fake):
        def make_instance(self, n):
            raise TypeError("needs arguments")

    async def go():
        m = DeviceManager.demo(1)
        c = await client([NoClone(m, "z")], m)
        apps = await (await c.get("/api/apps")).json()
        assert apps[0]["can_instance"] is False
        assert (await c.post("/api/apps/z/instance")).status == 409
        await c.close()
    run(go())


def test_real_apps_clone_with_own_id():
    from websdr.apps.fm.app import FmApp
    m = DeviceManager.demo(2)
    inst = FmApp(m).make_instance(2)
    assert inst.id == "fm-2" and inst.base_id == "fm" and inst.title.endswith("#2") and isinstance(inst, FmApp)
    t = TetraApp(m, demo=True).make_instance(3)
    assert t.id == "tetra-3" and t.demo_default is True and t.hub is not TetraApp(m).hub


def test_shell_shutdown_releases_everything():
    async def go():
        m = DeviceManager.demo(2)
        a = Fake(m, "a")
        c = await client([a], m)
        await c.post("/api/apps/a/activate")
        await c.close()
        assert m.holds(a) == [] and len(m.free_slots()) == 2
    run(go())


# ------------------------------------------------------------------------------------------- TETRA on a leased slot

def test_tetra_uses_leased_slot_index(monkeypatch):
    import websdr.apps.tetra.app as ta
    made = []

    class W:
        def __init__(self, hub, **kw):
            made.append(kw)
            self.error = None
        def start(self): pass
        def stop(self): pass
        def join(self, timeout=None): pass
        def is_alive(self): return True

    monkeypatch.setattr(ta.tserver, "RadioWorker", W)

    async def go():
        m = DeviceManager.rtl([0, 1], scan=False)             # slots only; nothing is opened
        t = TetraApp(m)
        t.device_pref = "rtl1"
        await t.activate(freq_mhz=400.0)
        assert made[-1]["device"] == 1 and [s.id for s in m.holds(t)] == ["rtl1"]
        await t.deactivate()
        t.device_pref = "auto"
        await t.activate(freq_mhz=400.0)
        assert made[-1]["device"] == 0
        await t.deactivate()
        assert m.holds(t) == []
    run(go())
