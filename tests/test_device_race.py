"""Switching tabs very quickly must not leave a zombie holding the dongle (apps preempted while still opening it)."""
import asyncio
import threading
import time

import pytest

from websdr.apps.fm.app import FmApp
from websdr.apps.ism.app import IsmApp
from websdr.apps.lora.app import LoraApp
from websdr.device import DeviceError, DeviceManager, SyntheticDevice


class ExclusiveDongle:
    """Slow, exclusive hardware like a real rtl_tcp: a second open while another device holds it fails."""

    def __init__(self):
        self.lock, self.holder, self.claim_errors = threading.Lock(), None, 0

    def device(self):
        hw = self

        class Dev(SyntheticDevice):
            def open(self, *a, **k):
                time.sleep(0.25)
                with hw.lock:
                    if hw.holder is not None and hw.holder is not self:
                        hw.claim_errors += 1
                        raise DeviceError("usb_claim_interface error -6 (dongle in use)")
                    hw.holder = self
                super().open(*a, **k)

            def close(self):
                time.sleep(0.15)
                with hw.lock:
                    if hw.holder is self:
                        hw.holder = None
                super().close()
        return Dev(realtime=True)


async def _storm(order, delay):
    hw = ExclusiveDongle()
    mgr = DeviceManager(hw.device)
    apps = {"fm": FmApp(mgr), "ism": IsmApp(mgr), "lora": LoraApp(mgr)}
    results = {}

    async def go(name, i):
        try:
            await apps[name].activate()
            results[i] = "ok"
        except DeviceError as e:
            results[i] = str(e)

    tasks = []
    for i, name in enumerate(order):
        tasks.append(asyncio.create_task(go(name, i)))
        await asyncio.sleep(delay)
    await asyncio.gather(*tasks)
    state = (getattr(mgr.owner, "id", None), {n: a._running for n, a in apps.items()}, hw.holder is not None, hw.claim_errors)
    for a in apps.values():
        await a.shutdown()
    return state, hw.holder, results


@pytest.mark.parametrize("delay", [0.0, 0.05, 0.4])
@pytest.mark.parametrize("order", [["fm", "ism", "lora"], ["fm", "ism", "fm"]])
def test_fast_tab_switching_leaves_only_the_last_app_running(order, delay):
    (owner, running, held, claim_errors), holder_after, results = asyncio.run(_storm(order, delay))
    last = order[-1]
    assert owner == last and running[last] and sum(running.values()) == 1
    assert held                                  # the last app has the hardware...
    assert claim_errors == 0                     # ...and nobody ever tried to open it while another held it
    assert holder_after is None                  # everything is released after shutdown
    assert results[len(order) - 1] == "ok"
