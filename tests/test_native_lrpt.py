"""The C versions of the LRPT loops (websdr/native/lrpt.c) against the numpy ones, that are the reference."""
import sys
from pathlib import Path

import numpy as np
import pytest

from websdr import native
from websdr.apps.sat import decoders
from websdr.apps.sat.lrpt import conv, jpeg

sys.path.insert(0, str(Path(__file__).parent))
import lrpt_synth as synth  # noqa: E402


@pytest.fixture
def both(monkeypatch):
    """Runs a function with the C version and with the Python one."""
    if native.wait("lrpt") is None:
        pytest.skip("no C compiler, or WEBSDR_NATIVE=0")

    def run(f):
        monkeypatch.setattr(native, "ON", True)
        assert native.get("lrpt") is not None
        c = f()
        monkeypatch.setattr(native, "ON", False)
        assert native.get("lrpt") is None
        return c, f()
    return run


@pytest.mark.parametrize("noise", [0.3, 0.8, 3.0])
def test_viterbi_is_exact(both, noise):
    rng = np.random.default_rng(1)
    bits = rng.integers(0, 2, (3, 1500), dtype=np.uint8)
    soft = np.stack([1.0 - 2.0 * conv.encode(b).astype(np.float32) for b in bits])
    soft += noise * rng.standard_normal(soft.shape, dtype=np.float32)
    a, b = both(lambda: conv.viterbi_batch(soft))
    assert np.array_equal(a, b)
    a, b = both(lambda: conv.viterbi_batch(np.zeros((1, 200), np.float32)))      # all ties
    assert np.array_equal(a, b)


def test_huffman_is_exact(both):
    rng = np.random.default_rng(2)
    smooth = np.clip(rng.normal(128, 20, (14, 1, 1)) + 25 * rng.standard_normal((14, 8, 8)), 0, 255).astype(np.uint8)
    good = [jpeg.encode_segment(smooth, q) for q in (25, 60, 90)]
    cases = good + [g[:k] for g in good for k in (0, 1, 7, len(g) // 2)] + [rng.integers(0, 256, 200, dtype=np.uint8).tobytes() for _ in range(300)]
    for flips in range(100):
        d = bytearray(good[flips % 3])
        d[rng.integers(len(d))] ^= 1 << rng.integers(8)
        cases.append(bytes(d))
    for data in cases:
        (za, *a), (zb, *b) = both(lambda: jpeg.decode_coefficients(data))
        assert a == b and np.array_equal(za, zb) and za.dtype == zb.dtype


def _decode(iq, fs, offset, cuts):
    dec, events = decoders.create("lrpt", fs, offset), []
    for a, b in zip([0, *cuts], [*cuts, len(iq)]):
        events += dec.feed(iq[a:b])
    return dec.core, events + dec.finish()


@pytest.mark.parametrize("oqpsk,diff,es_n0", [(False, False, 12), (True, "nrzm", 6), (True, "nrzm", 3)])
def test_whole_decoder(both, oqpsk, diff, es_n0):
    fs = 480_000
    iq, _ = synth.make_iq({64: synth.test_image(8, 1, 0), 65: synth.test_image(8, 2, 1)}, fs, oqpsk=oqpsk, diff=diff, es_n0_db=es_n0, cfo_hz=900.0,
                          cfo_drift=20.0, ppm=20.0, lead_noise_s=0.2)
    iq = (iq * np.exp(2j * np.pi * 50e3 / fs * np.arange(len(iq)))).astype(np.complex64)
    cuts = np.sort(np.random.default_rng(3).integers(0, len(iq), 60)).tolist()
    (c, ec), (p, ep) = both(lambda: _decode(iq, fs, 50e3, cuts))
    a, b = c.status(), p.status()
    assert b["frames_ok"] >= 15
    for k in ("state", "modulation", "diff", "orientation", "symbols", "frames", "frames_ok", "frames_bad", "packets", "mcus", "lines", "channels", "slips"):
        assert a[k] == b[k], k
    assert abs(a["cfo_hz"] - b["cfo_hz"]) < 0.01 and abs(a["snr_db"] - b["snr_db"]) < 0.001
    assert [e.kind for e in ec] == [e.kind for e in ep]
    assert np.array_equal(ec[-1].data["image"], ep[-1].data["image"])


def test_changes_in_the_middle(monkeypatch):
    """The C version may be ready when a pass has already begun."""
    if native.wait("lrpt") is None:
        pytest.skip("no C compiler, or WEBSDR_NATIVE=0")
    fs = 480_000
    iq, _ = synth.make_iq({64: synth.test_image(8, 1, 0)}, fs, oqpsk=True, diff="nrzm", es_n0_db=8)
    images = []
    for period in (0, 1, 7):                # always Python, changing at every block, every 7
        dec = decoders.create("lrpt", fs, 0.0)
        for k, a in enumerate(range(0, len(iq), 24_000)):
            monkeypatch.setattr(native, "ON", bool(period and k // period % 2))
            dec.feed(iq[a:a + 24_000])
        images.append(dec.finish()[-1].data["image"])
    assert len(images[0]) >= 48
    assert all(np.array_equal(images[0], i) for i in images[1:])
