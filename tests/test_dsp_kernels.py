"""The fast kernels must give what the plain scipy / numpy expressions give, whatever the block sizes."""
import numpy as np
import pytest
from scipy import signal

from websdr.apps.adsb.demod import _HALF, _interpolate
from websdr.backends import Decimator
from websdr.dsp import FirDecimator, iq_from_int, iq_from_u8

RNG = np.random.default_rng(3)


def noise(n):
    return (RNG.standard_normal(n) + 1j * RNG.standard_normal(n)).astype(np.complex64)


@pytest.mark.parametrize("taps,down", [(133, 9), (33, 2), (49, 3), (301, 66), (17, 25), (24, 24)])
def test_fir_decimator_matches_upfirdn(taps, down):
    h, x = signal.firwin(taps, 0.8 / down), noise(5000)
    ref = signal.upfirdn(h.astype(np.float32), x, 1, down)
    f = FirDecimator(h, down)
    for first, count in ((0, 1), (0, 40), (3, 17), (0, len(ref))):               # includes both edges (zero padded)
        y = f.run(x, first * down, count)
        assert y.dtype == np.complex64 and np.abs(y - ref[first:first + count]).max() < 5e-6
    assert len(f.run(x, 0, 0)) == 0


@pytest.mark.parametrize("k", [2, 3, 8])
def test_stream_decimator_is_block_independent(k):
    d, x = Decimator(k), noise(k * 3000)
    ref = signal.lfilter(d.taps, [1.0], x)[::k]
    cuts = np.cumsum([1, 2, 7, 500, 1000]) * k
    y = np.concatenate([d(b) for b in np.split(x, cuts)])
    assert np.abs(y - ref).max() < 5e-6


def test_iq_conversions():
    raw = RNG.integers(0, 256, 2000, dtype=np.uint8)
    old = (raw.astype(np.float32) - 127.5) / 127.5
    assert np.array_equal(iq_from_u8(raw.tobytes()), old[0::2] + 1j * old[1::2])
    i16 = RNG.integers(-2048, 2048, 2000).astype("<i2")
    assert np.array_equal(iq_from_int(i16.tobytes(), "<i2", 2048.0).imag, i16[1::2].astype(np.float32) / 2048.0)


def test_adsb_interpolator_matches_correlate():
    x = noise(1000)
    assert np.abs(_interpolate(x) - np.correlate(x, _HALF, "valid")).max() < 1e-5
