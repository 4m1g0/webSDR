"""The 433 MHz app decodes bursts with the ported rtl_433 protocol library (legacy decoders are only a fallback)."""
import json

import pytest

from websdr.apps.ism import synth
from websdr.apps.ism.app import IsmApp
from websdr.device import DeviceManager

from tests.test_ism import IQ_CASES, chain


def _app():
    return IsmApp(DeviceManager.demo(1))


@pytest.mark.parametrize("model,build", IQ_CASES, ids=[c[0] for c in IQ_CASES])
def test_app_decodes_burst_with_rtl433(model, build, monkeypatch):
    import websdr.apps.ism.app as appmod
    monkeypatch.setattr(appmod, "decode_burst", lambda b: None)     # no legacy fallback: rtl433 must do it
    app = _app()
    bursts = chain(build(), 250000, f_off=4000.0)
    assert len(bursts) == 1
    msgs = app._handle_burst(bursts[0])
    events = [json.loads(m) for m in msgs if json.loads(m)["type"] == "event"]
    assert events, "burst not decoded"
    assert app.counts["decoded"] == 1 and app.counts["unknown"] == 0
    assert all("rssi" not in e["fields"] and "mod" not in e["fields"] for e in events)


def test_noise_burst_stays_unknown():
    app = _app()
    bursts = chain(synth.nexus(62, 1, 21.5, 46, repeats=2), 250000, f_off=4000.0, amp=0.05, noise=0.2, seed=3)
    for b in bursts:
        app._handle_burst(b)
    assert app.counts["decoded"] == 0
