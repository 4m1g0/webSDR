"""The C versions of the ADS-B search and of the LoRa channel filter against the Python ones."""
import numpy as np
import pytest

from websdr import native
from websdr.apps.adsb.demod import FS, ModeSReceiver
from websdr.apps.lora.dsp import ChannelFilter


@pytest.fixture
def both(monkeypatch):
    if native.wait("adsb") is None or native.wait("dsp") is None:
        pytest.skip("no C compiler, or WEBSDR_NATIVE=0")

    def run(f):
        out = []
        for on in (True, False):
            monkeypatch.setattr(native, "ON", on)
            out.append(f())
        return out
    return run


def noise(n, seed=1):
    rng = np.random.default_rng(seed)
    return (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex64)


def test_adsb_candidates(both):
    """Noise full of things that look like a preamble, and frames of random bits at any fraction of a sample."""
    rng = np.random.default_rng(2)
    n = FS // 2
    fine = np.zeros(4 * n, np.float32)                                       # 8 MS/s, to place the pulses between samples
    for at in rng.integers(0, 4 * n - 4 * 260, 300).tolist():
        amp = rng.uniform(3, 30)
        df = int(rng.choice([17, 11, 4, 5, 20]))
        bits = np.concatenate(([df >> k & 1 for k in (4, 3, 2, 1, 0)], rng.integers(0, 2, 107)))
        starts = np.concatenate(([0, 2, 7, 9], 16 + 2 * np.arange(112) + (1 - bits)))
        for s in starts.tolist():
            fine[at + 4 * s:at + 4 * s + 4] += amp
    x = (fine.reshape(n, 4).mean(axis=1) * np.exp(2j * np.pi * 0.01 * np.arange(n)) + 0.5 * noise(n, 3)).astype(np.complex64)

    def run():
        r, out = ModeSReceiver(), []
        for a in range(0, n, 70_001):
            out += [(c.start, c.data, c.half) for c in r.demod.process(x[a:a + 70_001])]
        return out, r.demod.noise
    (c, cn), (p, pn) = both(run)
    assert len(p) > 300 and abs(cn - pn) < 1e-5 * pn
    assert len(set(c) ^ set(p)) <= len(p) // 500                             # only a tie in the last bit of a float may change one


@pytest.mark.parametrize("fs,offset,bw", [(1_024_000, -200e3, 125e3), (1_920_000, 300_100.5, 500e3), (250_000, 0.0, 125e3), (2_400_000, 1e5, 250e3)])
def test_lora_channel_filter(both, fs, offset, bw):
    x = noise(200_000)

    def run():
        f = ChannelFilter(fs, offset, bw)
        return np.concatenate([f.process(x[a:a + 33_333]) for a in range(0, len(x), 33_333)])
    c, p = both(run)
    assert c.dtype == p.dtype and len(c) == len(p) and np.abs(c - p).max() < 2e-5 * np.abs(p).max()
