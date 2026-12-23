"""Band mapper, shared tuner and stacked receivers, on signals whose exact value is known."""
import threading
import time

import numpy as np
import pytest

from websdr.device import DeviceError, SdrDevice
from websdr.share import BandMapper, SharedTuner, StackedDevice, TunerView, plan


def tone(f, fs, n, a=1.0):
    return (a * np.exp(2j * np.pi * f * np.arange(n) / fs)).astype(np.complex64)


def peak(y, fs):
    """(frequency, amplitude, everything else relative to it in dB)."""
    y = y[len(y) // 8:]
    n = len(y)
    s = np.abs(np.fft.fft(y * np.hanning(n))) / (n / 2)
    k = int(np.argmax(s))
    rest = s.copy()
    rest[np.mod(np.arange(k - 8, k + 9), n)] = 0
    return np.fft.fftfreq(n, 1 / fs)[k], s[k], 20 * np.log10(rest.max() / s[k] + 1e-12)


@pytest.mark.parametrize("fi,fo", [(2.4e6, 1.024e6), (2.4e6, 2.0e6), (2.4e6, 250e3), (2.4e6, 1.8e6), (1.024e6, 2.4e6), (2.4e6, 2.4e6), (8e6, 2.4e6)])
@pytest.mark.parametrize("shift", [0.0, 123456.7, -301000.0])
def test_mapper_moves_a_tone_exactly(fi, fo, shift):
    m = BandMapper(fi, fo, shift)
    f = shift + 0.13 * min(fi, fo)
    x = tone(f, fi, int(fi * 0.1), 0.5)
    y = np.concatenate([m.process(b) for b in np.array_split(x, 13)])
    y = y[len(y) // 8:]
    z = y * np.exp(-2j * np.pi * (f - shift) * np.arange(len(y)) / fo)              # must be a constant: right frequency, level and phase
    a = z.mean()
    assert abs(abs(a) - 0.5) < 1e-3 and np.abs(z - a).max() < 1e-3


def test_mapper_is_block_independent_and_continuous():
    x = tone(77e3, 2.4e6, 240000)
    a = BandMapper(2.4e6, 1.024e6, 50e3).process(x)
    m = BandMapper(2.4e6, 1.024e6, 50e3)
    b = np.concatenate([m.process(c) for c in np.array_split(x, 101)])
    assert np.allclose(a[:len(b)], b, atol=1e-6)
    d = np.angle(a[3000:] * np.conj(a[2999:-1]))                     # constant phase step: no jump between FFT blocks
    assert np.ptp(d) < 1e-3


def test_mapper_never_aliases():
    # view reaching beyond the captured band: a strong signal at the far edge must not wrap around into it
    y = BandMapper(2.4e6, 2.4e6, 900e3).process(tone(-1.15e6, 2.4e6, 240000))
    assert np.abs(y[5000:]).max() < 1e-3
    y = BandMapper(2.4e6, 1.024e6, 0).process(tone(620e3, 2.4e6, 240000))
    assert np.abs(y[5000:]).max() < 1e-3


def test_plan():
    fm, lora = (100e6, 2_400_000, 1.92e6), (100.5e6, 1_024_000, 0.8192e6)
    assert plan("rtl", [lora]) == (100.5e6, 1_024_000)
    assert plan("rtl", [fm, lora]) == (100e6, 2_400_000)                            # inside the first one: it does not move
    assert plan("rtl", [fm, (103e6, 1_024_000, 100e3)]) is None
    c, r = plan("rtl", [(144.8e6, 1_024_000, 100e3), (146.5e6, 1_024_000, 100e3)])   # none covers both: wider and in the middle
    assert r == 2_400_000 and abs(c - 145.65e6) < 1
    assert plan("hackrf", [fm, (103e6, 1_024_000, 100e3)])[1] == 4_800_000


class Radio(SdrDevice):
    """Carriers at absolute frequencies, paced; counts what is done to it."""
    kind = "rtl"
    SIGNALS = {100.0e6: 0.2, 100.7e6: 0.1, 102.0e6: 0.15, 98.9e6: 0.12}

    def __init__(self, gain_error=1.0):
        super().__init__()
        self.opened, self.log, self.n, self.k = False, [], 0, gain_error
        self.rng = np.random.default_rng(1)

    def open(self, c, r, gain=None, ppm=0):
        self.center_hz, self.sample_rate, self.gain, self.ppm, self.opened = c, r, gain, ppm, True
        self.log.append(("open", c, r))
        self.t0 = time.monotonic()

    def read(self, n):
        if not self.opened:
            raise DeviceError("closed")
        c, fs, t = self.center_hz, self.sample_rate, (self.n + np.arange(n)) / self.sample_rate
        x = 1e-4 * (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n))
        for f, a in self.SIGNALS.items():
            if abs(f - c) < fs / 2:
                x = x + a * np.exp(2j * np.pi * (f - c) * t)
        self.n += n
        time.sleep(max(0, self.t0 + self.n / fs - time.monotonic()))
        return (self.k * x).astype(np.complex64)

    def retune(self, c): self.center_hz = c; self.log.append(("tune", c))
    def set_sample_rate(self, r): self.sample_rate = r; self.log.append(("rate", r)); self.t0 = time.monotonic() - self.n / r
    def set_gain(self, g): self.gain = g
    def set_ppm(self, p): self.ppm = p
    def close(self): self.opened = False


def strongest(v, n=None):
    y = v.read(n or v.sample_rate // 5)
    f, a, _ = peak(y, v.sample_rate)
    return v.center_hz + f, a


def test_two_views_each_with_its_own_band():
    raw = Radio()
    t = SharedTuner("rtl", lambda: raw)
    a, b = TunerView(t, "rtl", "x", "A"), TunerView(t, "rtl", "x", "B", need_hz=100e3)
    a.open(100e6, 2_400_000, 20)
    direct = a.read(1000)
    assert direct.dtype == np.complex64 and a._mapper is None                      # alone: straight from the radio
    b.open(100.7e6, 1_024_000)
    assert raw.log == [("open", 100e6, 2_400_000)] and raw.gain == 20               # the guest moved nothing
    f, amp = strongest(b)
    assert abs(f - 100.7e6) < 50 and abs(amp - 0.1) < 0.02
    assert abs(strongest(a)[0] - 100.0e6) < 50
    b.retune(99.9e6)
    b.read(100000)
    f, amp = strongest(b)
    assert abs(f - 100.0e6) < 50 and abs(amp - 0.2) < 0.04
    with pytest.raises(DeviceError, match="A receives"):
        b.retune(103e6)
    assert b.center_hz == 99.9e6 and strongest(b)[1] > 0.15                          # goes on as before
    with pytest.raises(DeviceError, match="B receives"):
        a.retune(110e6)
    a.close()
    b.retune(102.0e6)                                                               # alone now: the radio follows it
    b.read(200000)
    assert abs(strongest(b)[0] - 102.0e6) < 50 and raw.opened
    with pytest.raises(DeviceError):
        a.read(10)
    b.close()
    assert not raw.opened


def test_radio_failure_reaches_every_view_and_close_unblocks_a_read():
    raw = Radio()
    t = SharedTuner("rtl", lambda: raw)
    a, b = TunerView(t, "rtl", "x"), TunerView(t, "rtl", "x", need_hz=1e5)
    a.open(100e6, 1_024_000); b.open(100.1e6, 250_000)
    raw.opened = False
    for v in (a, b):
        with pytest.raises(DeviceError):
            for _ in range(50):
                v.read(100000)
    raw2 = Radio()
    v = TunerView(SharedTuner("rtl", lambda: raw2), "rtl", "x")
    v.open(100e6, 1_024_000)
    got = []

    def rd():
        try:
            v.read(50_000_000)
        except DeviceError as e:
            got.append(str(e))
    th = threading.Thread(target=rd); th.start()
    time.sleep(0.1); v.close(); th.join(2)
    assert got == ["device is closed"]


def test_a_slow_app_loses_its_own_samples_only():
    raw = Radio()
    t = SharedTuner("rtl", lambda: raw)
    a, b = TunerView(t, "rtl", "x"), TunerView(t, "rtl", "x", need_hz=1e5)
    a.open(100e6, 1_024_000); b.open(100.1e6, 256_000)
    for _ in range(24):
        a.read(102_400)
    assert b.q.dropped > 0 and a.q.dropped == 0 and b.q.size <= 1.5 * 256_000 + 20000


def test_stack_joins_two_radios_with_level_correction():
    p = [Radio(), Radio(gain_error=0.5)]
    d = StackedDevice(p)
    with pytest.raises(DeviceError):
        d.open(100.5e6, 6_000_000)
    d.open(100.5e6, 4_000_000)
    assert [x.center_hz for x in p] == [99.5e6, 101.5e6]
    y = d.read(800_000)[100_000:]
    s = np.abs(np.fft.fft(y * np.hanning(len(y)))) / (len(y) / 2)
    f = 100.5e6 + np.fft.fftfreq(len(y), 1 / 4e6)
    amp = {k: s[np.abs(f - k) < 100].max() for k in Radio.SIGNALS}
    assert all(abs(amp[k] - a) < 0.15 * a for k, a in Radio.SIGNALS.items())         # both halves at the level of the first radio
    far = np.min([np.abs(f - k) for k in Radio.SIGNALS], axis=0) > 5e3
    assert s[far].max() < 2e-3                                                      # no images, no seam artefacts
    d.retune(101.5e6)
    y = d.read(800_000)[100_000:]
    pf, a, _ = peak(y, 4e6)
    assert abs(101.5e6 + pf - 100.0e6) > 0 and [x.center_hz for x in p] == [100.5e6, 102.5e6]
    p[1].opened = False
    with pytest.raises(DeviceError):
        for _ in range(40):
            d.read(400_000)
    d.close()
