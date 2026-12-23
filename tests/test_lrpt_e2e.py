"""End-to-end LRPT tests: synthetic Meteor-M transmitter (tests/lrpt_synth.py) -> IQ with noise / CFO / Doppler drift /
clock error -> LrptDecoder -> images.  Synthetic only: nothing here proves agreement with a real satellite (see
tests/test_lrpt_real.py and docs/lrpt.md for the real-data checks)."""
import functools
import os
import sys
import time

import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(__file__))
import lrpt_synth as S  # noqa: E402
from websdr.apps.sat.lrpt import LrptDecoder  # noqa: E402

APIDS = (64, 65, 66)


@functools.lru_cache(maxsize=None)
def scene(stripes):
    return {64: S.test_image(stripes, 1, 0), 65: S.test_image(stripes, 2, 1), 66: S.test_image(stripes, 3, 2)}


@functools.lru_cache(maxsize=None)
def reference(stripes):
    return {a: S.reference_image(img) for a, img in scene(stripes).items()}


def run(iq, fs, chunk=1 << 16, **kw):
    dec = LrptDecoder(fs, **kw)
    for i in range(0, len(iq), chunk):
        dec.feed(iq[i:i + chunk])
    dec.flush()
    return dec


def check_images(dec, stripes, min_psnr_ref=60.0, min_psnr_src=28.0):
    im = dec.images()
    assert sorted(im) == list(APIDS)
    for a in APIDS:
        assert im[a].shape == (stripes * 8, 1568), im[a].shape
        assert S.psnr(im[a], reference(stripes)[a]) >= min_psnr_ref  # identical to the lossless-channel decode
        assert S.psnr(im[a], scene(stripes)[a]) >= min_psnr_src  # similar to the original picture (lossy codec)


@pytest.mark.parametrize("name, fs, kw", [
    ("qpsk plain 250k", 250_000, dict(oqpsk=False, diff=False, cfo_hz=2500, cfo_drift=30, ppm=20)),
    ("oqpsk nrzm 1M", 1_000_000, dict(oqpsk=True, diff="nrzm", cfo_hz=-3000, cfo_drift=-40)),
    ("oqpsk symbol-diff 144k", 144_000, dict(oqpsk=True, diff="symbol", cfo_hz=1500)),
    ("qpsk nrzm 288k exact rate", 288_000, dict(oqpsk=False, diff="nrzm", cfo_hz=-800, ppm=-25)),
])
def test_roundtrip_modes_and_sample_rates(name, fs, kw):
    stripes = 4
    iq, _ = S.make_iq(scene(stripes), fs, es_n0_db=8.0, **kw)
    dec = run(iq, fs)
    st = dec.status()
    assert st["locked"] and st["frames_bad"] == 0 and st["rs_failed"] == 0, st
    assert st["modulation"] == ("oqpsk" if kw["oqpsk"] else "qpsk")
    assert st["diff"] == {False: "none", "nrzm": "nrzm", "symbol": "symbol"}[kw["diff"]]
    assert abs(st["cfo_hz"] - kw["cfo_hz"]) < 100  # (drift ends the recording some Hz away)
    if kw["diff"] != "symbol":  # (no SNR estimate for the soft per-rail differential variant)
        assert st["snr_db"] is not None and abs(st["snr_db"] - 8.0) < 2.0  # EVM-based estimate of Es/N0
    assert st["channels"] == list(APIDS) and st["lines"] == stripes and st["packets"] > 100
    check_images(dec, stripes)


@pytest.mark.parametrize("rotate90, swap", [(1, False), (2, False), (3, False), (0, True), (1, True)])
@pytest.mark.parametrize("oqpsk", [False, True])
def test_phase_ambiguity_and_iq_swap_are_resolved(rotate90, swap, oqpsk):
    stripes = 3
    iq, _ = S.make_iq(scene(stripes), 250_000, oqpsk=oqpsk, es_n0_db=9.0, cfo_hz=1000, rotate90=rotate90, swap_iq=swap)
    dec = run(iq, 250_000, modulation="oqpsk" if oqpsk else "qpsk", diff=False)
    st = dec.status()
    assert st["locked"] and st["rs_failed"] == 0
    check_images(dec, stripes)


def test_low_snr_still_decodes():
    """Es/N0 = 3.5 dB (a K=7 rate-1/2 code + RS needs ~2.5-3 dB) with Doppler drift and clock error."""
    stripes = 6
    iq, _ = S.make_iq(scene(stripes), 250_000, oqpsk=True, diff=False, es_n0_db=3.5, cfo_hz=-2200, cfo_drift=50,
                      ppm=15, seed=11)
    dec = run(iq, 250_000)
    st = dec.status()
    assert st["locked"] and st["frames_ok"] >= 0.9 * st["frames"], st
    assert st["rs_corrected"] > 0  # the RS code is really being used
    im = dec.images()
    good = np.mean([np.mean(np.all(im[a] == reference(stripes)[a], axis=1)) for a in APIDS])
    assert good > 0.85  # most rows perfect; a few may be lost with their frame


def test_noise_only_does_not_lock_or_hallucinate():
    rng = np.random.default_rng(0)
    iq = (rng.normal(size=600_000) + 1j * rng.normal(size=600_000)).astype(np.complex64)
    dec = run(iq, 250_000)
    st = dec.status()
    assert not st["locked"] and st["frames"] == 0 and st["packets"] == 0 and dec.images() == {}


def test_status_fields_and_composite():
    stripes = 3
    iq, _ = S.make_iq(scene(stripes), 250_000, oqpsk=False, es_n0_db=10, cfo_hz=300)
    dec = run(iq, 250_000)
    st = dec.status()
    for k in ("state", "locked", "modulation", "diff", "cfo_hz", "carrier_lock", "snr_db", "evm_pct", "frames",
              "frames_ok", "frames_bad", "rs_corrected", "rs_failed", "packets", "mcus", "lines", "channels",
              "realtime_factor", "symbols"):
        assert k in st
    rgb = dec.composite(66, 65, 64)
    assert rgb.shape == (stripes * 8, 1568, 3) and rgb.dtype == np.uint8
    raw = dec.composite(66, 65, 64, equalize=False)
    assert np.array_equal(raw[:, :, 0], dec.images()[66])
    assert dec.composite(66, 65, 69)[:, :, 2].max() == 0  # channel not received -> black


def test_realtime_factor_on_one_core():
    """Reports (and loosely checks) the speed: the decode must not be slower than the signal."""
    stripes = 6
    fs = 250_000
    iq, _ = S.make_iq(scene(stripes), fs, oqpsk=True, diff="nrzm", es_n0_db=8, cfo_hz=1500)
    t0 = time.process_time()
    dec = run(iq, fs)
    cpu = time.process_time() - t0
    factor = len(iq) / fs / cpu
    print(f"LRPT decode speed: {factor:.2f}x realtime at {fs} S/s (one core, includes OQPSK/QPSK auto search)")
    assert dec.status()["locked"] and factor > 1.0
