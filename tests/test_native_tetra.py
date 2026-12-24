"""The C versions of the TETRA loops against the Python ones."""
import numpy as np
import pytest

from tetra_sdr import cli, coding as cd, phy, synth
from tetra_sdr.decoder import Decoder
from websdr import native


@pytest.fixture
def both(monkeypatch):
    if native.wait("tetra") is None:
        pytest.skip("no C compiler, or WEBSDR_NATIVE=0")

    def run(f):
        out = []
        for v in "10":
            monkeypatch.setattr(native, "ON", v == "1")
            assert (native.get("tetra") is not None) == (v == "1")
            out.append(f())
        return out
    return run


@pytest.mark.parametrize("geom", [cd.SCH_S, cd.SCH_H, cd.SCH_F])
def test_channel_coding_is_exact(both, geom):
    k5, a, k1 = geom
    rng = np.random.default_rng(4)
    good = 0
    for errors in list(range(0, 60, 3)) + [k5 // 2]:
        init = int(rng.integers(0, 1 << 32))
        x = cd.encode_punctured(rng.integers(0, 2, k1).astype(np.uint8), init, a, k5)
        x[rng.choice(k5, errors, replace=False)] ^= 1
        (b, ok, ber), (b2, ok2, ber2) = both(lambda: cd.decode_punctured(x, init, a, k1))
        assert np.array_equal(b, b2) and b.dtype == b2.dtype and ok == ok2 and ber == ber2
        good += ok
    assert good >= 2


def test_scrambler_and_aach_are_exact(both):
    rng = np.random.default_rng(5)
    for n in (0, 1, 30, 432):
        x, init = rng.integers(0, 2, n).astype(np.uint8), int(rng.integers(0, 1 << 32))
        c, p = both(lambda: cd.scramble(x, init))
        assert np.array_equal(c, p)
    for _ in range(100):                    # any 30 bits: most are far from every code word, and several are at the same distance
        x = rng.integers(0, 2, 30).astype(np.uint8)
        (c, ok), (p, ok2) = both(lambda: cd.rm3014_decode(x))
        assert np.array_equal(c, p) and ok == ok2


@pytest.mark.parametrize("fs,offset", [(1_800_000, 250_000), (2_160_000, -100_300.5), (288_000, 0.0)])
def test_front_end(both, fs, offset):
    rng = np.random.default_rng(6)
    iq = (rng.standard_normal(120_000) + 1j * rng.standard_normal(120_000)).astype(np.complex64)
    down = fs // phy.FS_WORK

    def run():
        fe = phy.Frontend(fs, offset)
        return np.concatenate([fe.process(iq[a:a + 700 * down]) for a in range(0, len(iq), 700 * down)])
    keep = iq.copy()
    c, p = both(run)
    assert np.array_equal(iq, keep)         # the samples belong to the caller
    assert len(c) == len(p) and np.abs(c - p).max() < 1e-5 * np.abs(p).max()


@pytest.mark.parametrize("signal", ["tmo", "weak", "dmo", "noise"])
def test_whole_decoder(both, signal):
    if signal == "noise":
        rng = np.random.default_rng(7)
        iq = (rng.standard_normal(3_600_000) + 1j * rng.standard_normal(3_600_000)).astype(np.complex64)
    else:
        iq = synth.make_dmo_sync() if signal == "dmo" else synth.make_downlink(seconds=2.0, snr_db=-8 if signal == "tmo" else -17, cfo_hz=-2000)

    def run():
        events, bursts = [], []
        dec = Decoder(lambda e: events.append((e.kind, e.text, repr(e.data))))
        process = dec.process
        dec.process = lambda b: (bursts.append((b.kind, b.start, b.bits.tobytes())), process(b))
        cli.run_stream([iq[i:i + 262_125] for i in range(0, len(iq), 262_125)], 1_800_000, 250_000, dec, status_every=0)
        return events, bursts, dec.state.bursts_ok, dec.state.bursts_bad
    c, p = both(run)
    assert c == p
    assert signal == "noise" or len(p[1]) >= 5
