"""TETRA (own `rtl_sdr -d N` process) and FM (rtl_tcp device) must be able to run at the same time on two receivers."""
import asyncio

from websdr.apps.fm.app import FmApp
from websdr.apps.tetra import app as tetra_app
from websdr.apps.tetra.app import TetraApp
from websdr.device import DeviceManager


class StubWorker:
    started = []

    def __init__(self, hub, *, freq_hz, gain, ppm, device, sdr_device=None, rate=None, offset=None):
        self.device, self.freq_hz = device, freq_hz
        self.alive = False
        self.error = None

    def start(self):
        self.alive = True
        StubWorker.started.append(self)

    def is_alive(self):
        return self.alive

    def stop(self):
        self.alive = False

    def join(self, timeout=None):
        pass


def run(coro):
    return asyncio.run(coro)


def _setup(monkeypatch, n):
    StubWorker.started.clear()
    monkeypatch.setattr(tetra_app.tserver, "RadioWorker", StubWorker)
    m = DeviceManager.demo(n)
    return m, FmApp(m), TetraApp(m)


def test_tetra_and_fm_run_together_on_two_receivers(monkeypatch):
    async def go(first):
        m, fm, tetra = _setup(monkeypatch, 2)
        order = [fm, tetra] if first == "fm" else [tetra, fm]
        for a in order:
            if a is tetra:
                await tetra.activate(freq_mhz=400.0)
            else:
                await fm.activate()
        assert fm.status()["running"] and tetra.status()["running"]          # nobody was preempted
        sf, st = m.holds(fm), m.holds(tetra)
        assert len(sf) == 1 and len(st) == 1 and sf[0] is not st[0]
        assert StubWorker.started[-1].device == st[0].index                    # rtl_sdr -d <leased slot index>
        await fm.deactivate()
        await tetra.deactivate()
        assert m.free_slots() == m.slots
    run(go("fm"))
    run(go("tetra"))


def test_with_a_single_receiver_the_newcomer_takes_over(monkeypatch):
    async def go():
        m, fm, tetra = _setup(monkeypatch, 1)
        await fm.activate()
        await tetra.activate(freq_mhz=400.0)
        assert tetra.status()["running"] and not fm.status()["running"]       # old behaviour with one dongle
        await tetra.deactivate()
    run(go())


def test_pinning_each_app_to_its_own_receiver(monkeypatch):
    async def go():
        m, fm, tetra = _setup(monkeypatch, 3)
        fm.device_pref, tetra.device_pref = "demo2", "demo0"
        await fm.activate()
        await tetra.activate(freq_mhz=400.0)
        assert [s.id for s in m.holds(fm)] == ["demo2"] and [s.id for s in m.holds(tetra)] == ["demo0"]
        assert StubWorker.started[-1].device == 0
        await fm.deactivate()
        await tetra.deactivate()
    run(go())


def test_tetra_requires_a_frequency(monkeypatch):
    async def go():
        m, fm, tetra = _setup(monkeypatch, 1)
        try:
            await tetra.activate()
        except ValueError:
            return
        raise AssertionError("TETRA must not start without a frequency")
    run(go())
