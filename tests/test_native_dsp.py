"""The C versions of the filters, FM and RDS against the Python ones."""
import datetime as dt

import numpy as np
import pytest
from scipy import signal

from websdr import native
from websdr.apps.fm import dsp
from websdr.apps.fm.rds import RdsDecoder
from websdr.apps.fm.rds_synth import rds_baseband
from websdr.apps.sat.lrpt.frontend import Frontend, StreamResampler
from websdr.dsp import FirDecimator, NativeFir, iq_from_u8


@pytest.fixture
def both(monkeypatch):
    if native.wait("dsp") is None or native.wait("lrpt") is None:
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


def close(a, b, tol=1e-5):
    assert a.dtype == b.dtype and a.shape == b.shape
    assert not len(a) or np.abs(a - b).max() <= tol * max(1e-9, np.abs(b).max())


def test_bytes_are_exact(both):
    raw = np.arange(256, dtype=np.uint8).repeat(3).tobytes()
    c, p = both(lambda: iq_from_u8(raw))
    assert np.array_equal(c, p) and c.dtype == p.dtype
    c, p = both(lambda: iq_from_u8(b""))
    assert len(c) == len(p) == 0


@pytest.mark.parametrize("taps,up,down", [(1, 1, 1), (15, 1, 3), (16, 1, 1), (301, 1, 25), (77, 3, 7), (640, 160, 441), (5, 7, 2)])
@pytest.mark.parametrize("cplx", [True, False])
def test_fir_is_upfirdn(taps, up, down, cplx):
    lib = native.wait("dsp")
    if lib is None:
        pytest.skip("no C compiler, or WEBSDR_NATIVE=0")
    h, x = np.random.default_rng(2).standard_normal(taps).astype(np.float32), noise(1000)
    x = x if cplx else x.real.copy()
    want = signal.upfirdn(h, x, up, down)
    close(NativeFir(h, up).run(lib, x, 0, down, len(want)), want.astype(x.dtype))
    y = NativeFir(h, up).run(lib, x, -5 * up * down, down, 5 * up + len(want) + 40 * up)          # outside the samples there are zeros
    close(y[5 * up:5 * up + len(want)], want.astype(x.dtype))
    assert not np.abs(y[-3:]).any()


def test_decimator(both):
    x, h = noise(5000), signal.firwin(129, 0.1)
    for start, count in ((0, 200), (-40, 30), (4990, 8), (100, 0)):
        close(*both(lambda: FirDecimator(h, 12).run(x, start, count)))


@pytest.mark.parametrize("fs,mode,offset", [(2_400_000, "wfm", 0.0), (1_024_000, "wfm", -150e3), (2_400_000, "nfm", 300e3), (1_920_000, "am", 100e3),
                                            (1_024_000, "usb", -50e3)])
def test_demodulator(both, fs, mode, offset):
    n = fs // 2
    t = np.arange(n) / fs
    if mode == "wfm":
        left, right = np.sin(2 * np.pi * 700 * t), np.sin(2 * np.pi * 1900 * t)
        mpx = 0.4 * (left + right) + 0.4 * (left - right) * np.sin(2 * np.pi * 38e3 * t) + 0.1 * np.sin(2 * np.pi * 19e3 * t)
        x = np.exp(2j * np.pi * (np.cumsum(75e3 * mpx) / fs + offset * t))
    elif mode == "nfm":
        x = np.exp(1j * (2 * np.pi * offset * t + 3 * np.sin(2 * np.pi * 800 * t)))
    else:
        x = (1 + 0.5 * np.sin(2 * np.pi * 800 * t)) * np.exp(2j * np.pi * offset * t)
    iq = (0.5 * x + 0.005 * noise(n)).astype(np.complex64)
    keep = iq.copy()

    def run():
        d, out = dsp.Demodulator(fs, mode, offset), []
        for a in range(0, n, fs // 20 + 1):                                     # blocks that are not a multiple of anything
            out.append(d.process(iq[a:a + fs // 20 + 1]))
        return np.concatenate(out), d.level_db, d.stereo
    (c, cl, cs), (p, pl, ps) = both(run)
    assert np.array_equal(iq, keep)
    close(c, p, 2e-4)
    assert abs(cl - pl) < 1e-3 and cs == ps == (mode == "wfm")


def test_changing_in_the_middle(monkeypatch):
    """The library is ready some seconds after the first block: the sound must go on without a step."""
    if native.wait("dsp") is None:
        pytest.skip("no C compiler, or WEBSDR_NATIVE=0")
    fs = 1_024_000
    t = np.arange(fs // 2) / fs
    mpx = 0.5 * np.sin(2 * np.pi * 1000 * t) + 0.1 * np.sin(2 * np.pi * 19e3 * t)
    iq = np.exp(2j * np.pi * (np.cumsum(75e3 * mpx) / fs + 1e5 * t)).astype(np.complex64)

    def run(on):
        d, out = dsp.Demodulator(fs, "wfm", 1e5), []
        for k, a in enumerate(range(0, len(iq), 40_000)):
            monkeypatch.setattr(native, "ON", on(k))
            out.append(d.process(iq[a:a + 40_000]))
        return np.concatenate(out)
    close(run(lambda k: k % 3 == 1), run(lambda k: False), 2e-4)


def test_lrpt_front_end(both):
    x = noise(400_000, 5)
    for fs in (1_920_000, 1_024_000):
        close(*both(lambda: np.concatenate([StreamResampler(fs, 288_000).feed(x), StreamResampler(fs, 288_000).feed(x[:9])])))

    def matched():
        f, got = Frontend(1_920_000), []
        f._acquire = lambda y: got.append(y)
        for a in range(0, len(x), 77_777):
            f.feed(x[a:a + 77_777])
        return got
    x = noise(1_000_000, 6)
    c, p = both(matched)
    close(c[0], p[0])


def test_rds(both):
    fs = 240_000.0
    x = rds_baseband(np.arange(int(4 * fs)), fs, pi=0xC201, ps="RADIO 1", rt="Now playing", pty=10, clock=dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc))
    x = (x + 0.02 * np.random.default_rng(3).standard_normal(len(x))).astype(np.float32)

    def run():
        d, bits = RdsDecoder(fs), []
        feed = d._feed_bits
        d._feed_bits = lambda b: (bits.append(b.copy()), feed(b))
        for a in range(0, len(x), 12_001):
            d.process(x[a:a + 12_001])
        return np.concatenate(bits), d._pub
    (c, cp), (p, pp) = both(run)
    assert np.array_equal(c, p) and len(p) > 4000 and cp == pp
