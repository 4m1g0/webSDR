"""The C versions of the rtl_433 loops against the Python ones: they must be identical."""
import numpy as np
import pytest

from websdr import native
from websdr.apps.ism.rtl433 import pulse_slicer
from websdr.apps.ism.rtl433.bitbuffer import BitBuffer
from websdr.apps.ism.rtl433.pulse_data import PulseData
from websdr.apps.ism.rtl433.pulse_detect import Demodulator
from websdr.apps.ism.rtl433.registry import get_devices


@pytest.fixture
def both(monkeypatch):
    if native.wait("ism") is None:
        pytest.skip("no C compiler, or WEBSDR_NATIVE=0")

    def run(f):
        out = []
        for on in (True, False):
            monkeypatch.setattr(native, "ON", on)
            out.append(f())
        return out
    return run


class Spy:
    """A device that notes every message instead of decoding it."""

    def __init__(self, dev, **timing):
        for k in ("modulation", "short_width", "long_width", "reset_limit", "gap_limit", "sync_width", "tolerance"):
            setattr(self, k, timing.get(k, getattr(dev, k)))
        self.got = []

    def account(self, b):
        self.got.append((b.num_rows, b.free_row, tuple(b.bits_per_row), tuple(b.syncs_before_row), bytes(b._flat)))
        return 1


def trains():
    rng = np.random.default_rng(1)
    unit = {k: [k, 2 * k, 3 * k] for k in (12, 25, 125, 250)}
    for n in (0, 1, 2, 40, 300, 1200):
        for u, widths in unit.items():
            j = max(1, u // 8)
            p, g = ((rng.choice(widths, n) + rng.integers(-j, j + 1, n)).tolist() for _ in range(2))
            for i in rng.integers(0, max(n, 1), n // 30).tolist():
                g[i] = int(rng.integers(1, 40) * 20 * u)                     # ends of messages and rows
            yield PulseData(p, g, sample_rate=250_000)
    yield PulseData([1] * 700, [1] * 699 + [30_000], sample_rate=250_000)
    yield PulseData([50] * 1200, [50] * 1200, sample_rate=1_024_000)
    yield PulseData([200_000, 5], [3, 200_000], sample_rate=250_000)         # overflows the rows


def test_slicers(both):
    seen, messages = {}, 0
    for d in get_devices():
        if d.modulation in pulse_slicer.SLICERS:
            seen.setdefault((d.modulation, d.short_width, d.long_width, d.reset_limit, d.gap_limit, d.sync_width, d.tolerance), d)
    kinds = {}
    for d in seen.values():                                                  # several timings of every kind
        kinds.setdefault(d.modulation, []).append(d)
    for devices in kinds.values():
        for d in devices[::max(1, len(devices) // 5)]:
            for pd in trains():
                def run():
                    s = Spy(d)
                    return pulse_slicer.slice(pd, s), s.got
                c, p = both(run)
                assert c == p, d.name
                messages += len(p[1])
    assert messages > 1000


@pytest.mark.parametrize("fast", [False, True])
@pytest.mark.parametrize("kind", ["ook", "fsk", "noise", "long"])
def test_detectors(both, kind, fast):
    rng = np.random.default_rng(3)
    am, fm = [np.full(3000, 40)], [np.zeros(3000)]
    for burst in range(3):
        for _ in range({"ook": 60, "fsk": 1, "noise": 30, "long": 1400}[kind]):
            hi = {"ook": 60, "fsk": 20_000, "noise": int(rng.integers(1, 40)), "long": 14}[kind] + int(rng.integers(0, 12))
            lo = {"ook": 100, "fsk": 50, "noise": int(rng.integers(1, 40)), "long": 14}[kind] + int(rng.integers(0, 12))
            am += [np.full(hi, 9000), np.full(lo, 40)]
            f = np.repeat(rng.choice([-7000, 7000], hi // 25 + 1), 25)[:hi] if kind in ("fsk", "ook") else rng.integers(-9000, 9000, hi)
            fm += [f, np.zeros(lo)]
        am.append(np.full(4000 + 30_000 * (burst == 1), 40))
        fm.append(np.zeros(len(am[-1])))
    am, fm = np.concatenate(am), np.concatenate(fm)
    am = np.maximum(0, am + rng.normal(0, 25, len(am))).astype(np.int32)
    fm = (fm + rng.normal(0, 900, len(fm))).astype(np.int32)

    class Handler:
        def __init__(self):
            self.got = []

        def ook(self, pd):
            self.got.append(("ook", repr(pd)))
            return 0

        def fsk(self, cands):
            self.got.append(("fsk", repr(cands)))
            return len(self.got) % 2                                         # also what happens when nothing is decoded

    def run():
        h, d = Handler(), Demodulator(fast=fast)
        n = d.run(am, fm, 250_000, 433.92e6, h)
        d.run(am[: len(am) // 2], fm[: len(am) // 2], 250_000, 433.92e6, h)  # the state goes on, and ends in the middle of a burst
        return n, h.got, d.stats, {k: v for k, v in vars(d.pd).items() if k != "am_np"}
    c, p = both(run)
    assert c == p and p[1]


def test_search(both):
    rng = np.random.default_rng(4)
    b = BitBuffer.from_rows(["".join(rng.choice(["0", "1"], n)) for n in (3, 60, 1500, 900)])
    for row in range(4):
        n = b.bits_per_row[row]
        for start in (0, 1, 13, n - 1, n, n + 9):
            for bits in (1, 6, 12):
                pattern = rng.integers(0, 256, 2).astype(np.uint8).tobytes()
                for pat in (pattern, list(pattern), bytearray(pattern)):
                    c, p = both(lambda: b.search(row, start, pat, bits))
                    assert c == p
