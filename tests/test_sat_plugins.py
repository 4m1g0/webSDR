"""Decoder plug-in registry and the LRPT adapter (synthetic Meteor transmitter from tests/lrpt_synth.py)."""
import os
import sys

import numpy as np
import pytest

from websdr.apps.sat import decoders as D
from websdr.apps.sat.decoders import lrpt as L

sys.path.insert(0, os.path.dirname(__file__))
import lrpt_synth as S  # noqa: E402


def test_registry_and_interface():
    assert set(D.REGISTRY) == {"sstv", "apt", "lrpt"}
    av = D.available()
    assert av["sstv"] and av["apt"] and av["lrpt"] == L.available()
    for name in ("sstv", "apt"):
        dec = D.create(name, 1_024_000, 0.0)
        assert isinstance(dec, D.Decoder) and dec.feed(np.zeros(10240, np.complex64)) == [] and dec.finish() == []
        dec.set_offset(1000.0)
        assert dec.offset_hz == 1000.0 and dec.last_audio is not None and len(dec.last_audio) > 0
    with pytest.raises(ValueError):
        D.create("nope", 1_024_000)


def test_decoder_events_have_the_documented_shape():
    from websdr.apps.sat import synth
    fs = 192000
    iq = synth.fm_modulate(synth.sstv_encode(synth.test_image(240, 320), "Robot36"), 24000, fs, 2500.0, noise=0.02)
    dec = D.create("sstv", fs, 0.0)
    ev = []
    for i in range(0, len(iq), 19200):
        ev += dec.feed(iq[i:i + 19200])
    ev += dec.finish()
    kinds = {e.kind for e in ev}
    assert {"image_start", "rows", "image"} <= kinds
    r = next(e for e in ev if e.kind == "rows")
    assert r.data["rows"].dtype == np.uint8 and r.data["rows"].shape[1:] == (320, 3)
    im = next(e for e in ev if e.kind == "image")
    assert im.data["image"].dtype == np.uint8 and im.data["complete"] is True and im.data["meta"]["mode"] == "Robot36"


@pytest.mark.skipif(not L.available(), reason="LRPT package not available")
def test_lrpt_plugin_decodes_synthetic_meteor_pass():
    fs, off = 1_920_000, 100_000.0
    stripes = 3
    scene = {64: S.test_image(stripes, 1, 0), 65: S.test_image(stripes, 2, 1), 66: S.test_image(stripes, 3, 2)}
    iq, _ = S.make_iq(scene, fs, es_n0_db=9.0, cfo_hz=1500.0, cfo_drift=20.0)
    t = np.arange(len(iq)) / fs
    iq = (iq * np.exp(2j * np.pi * off * t)).astype(np.complex64)      # carrier is not at the centre of the capture
    dec = D.create("lrpt", fs, off)
    ev = []
    for i in range(0, len(iq), 96000):
        dec.set_offset(off)
        ev += dec.feed(iq[i:i + 96000])
    ev += dec.finish()
    img = [e for e in ev if e.kind == "image"]
    assert img, [e.kind for e in ev]
    rgb = img[0].data["image"]
    assert rgb.shape == (stripes * 8, 1568, 3) and img[0].data["mode"] == "Meteor LRPT"
    assert set(img[0].data["extra"]) >= {"apid64", "apid65", "apid66"}
    assert img[0].data["meta"]["status"]["frames_bad"] == 0
    assert any(e.kind == "status" for e in ev) or len(iq) / fs < L.LrptPlugin.PREVIEW_PERIOD


def test_lrpt_plugin_reports_missing_package(monkeypatch):
    monkeypatch.setattr(L, "LrptDecoder", None)
    assert L.available() is False
    with pytest.raises(RuntimeError):
        L.LrptPlugin(1_920_000, 0.0)
