"""--max-rate: every app within the limit, and nothing changes without it."""
import pytest

from tetra_sdr import cli as tcli, phy, sources, synth
from tetra_sdr.decoder import Decoder
from websdr import rates, share
from websdr.apps.fm.app import FmApp
from websdr.apps.sonde.app import SondeApp
from websdr.apps.sweep.app import SweepApp
from websdr.apps.tetra.app import TetraApp
from websdr.cli import build_parser, make_apps
from websdr.device import DeviceManager


@pytest.fixture
def limit(monkeypatch):
    return lambda n: monkeypatch.setattr(rates, "limit", n)


def used(app):
    return {**getattr(app, "hw", {}), **getattr(app, "sw", {})}.get("sample_rate") or getattr(app, "rate", None) or getattr(app, "sample_rate", None)


def test_option():
    p = build_parser()
    assert p.parse_args([]).max_rate is None
    assert [p.parse_args(["--max-rate", t]).max_rate for t in ("1024000", "1024k", "1.024M")] == [1_024_000] * 3
    for bad in ("fast", "1000", "-1M", "nan"):
        with pytest.raises(SystemExit):
            p.parse_args(["--max-rate", bad])


def test_pick(limit):
    all_ = (250_000, 1_024_000, 2_400_000)
    assert rates.under(all_) == all_ and rates.pick(2_400_000, all_) == 2_400_000
    limit(2_000_000)
    assert rates.under(all_) == all_[:2] and rates.pick(2_400_000, all_) == 1_024_000 and rates.pick(250_000, all_) == 250_000
    limit(300_000)
    assert rates.under(all_[1:]) == (1_024_000,) and rates.pick(2_400_000, all_[1:]) == 1_024_000


@pytest.mark.parametrize("n,fm,sweep,sonde,tetra", [(None, 2_400_000, 2_400_000, 2_400_000, 1_800_000), (2_000_000, 1_920_000, 1_920_000, 1_920_000, 1_800_000),
                                                    (1_024_000, 1_024_000, 1_024_000, 1_024_000, 1_008_000), (300_000, 1_024_000, 1_024_000, 1_024_000, 288_000)])
def test_apps(limit, n, fm, sweep, sonde, tetra):
    limit(n)
    m = DeviceManager.demo(1, lambda d: None)
    assert [used(c(m)) for c in (FmApp, SweepApp, SondeApp, TetraApp)] == [fm, sweep, sonde, tetra]
    s = SondeApp(m)
    assert s.need_hz <= 0.9 * s.sample_rate
    others = {a.id: used(a) for a in make_apps(m, True)}
    assert others["adsb"] == 2_000_000 and others["ism"] == 250_000 and others["ais"] == others["dmr"] == 1_024_000


def test_shared_receiver(limit):
    needs = [(100e6, 1_024_000, 200e3), (101.5e6, 1_024_000, 200e3)]
    assert share.plan("rtl", needs)[1] == 1_920_000
    limit(1_024_000)
    assert share.plan("rtl", needs) is None


@pytest.mark.parametrize("fs", sorted(sources.LOWER_RATES))
def test_tetra_at_the_lower_rates(fs):
    """The same frames as at 1.8 MS/s."""
    offset = sources.LOWER_RATES[fs]
    assert fs % phy.FS_WORK == 0 and 2 * offset + 50e3 <= 0.9 * fs

    def events(rate, off):
        out, iq = [], synth.make_downlink(seconds=2.0, snr_db=15, offset_hz=off, fs=rate)
        dec = Decoder(out.append)
        tcli.run_stream([iq[i:i + 65536] for i in range(0, len(iq), 65536)], rate, off, dec, status_every=0)
        return [(e.kind, e.text.split("freq error")[0]) for e in out], dec.state.bursts_ok
    low, usual = events(fs, offset), events(sources.DEFAULT_RATE, sources.DEFAULT_OFFSET)
    assert low[0] == usual[0] and len(low[0]) > 5 and low[1] > 0.95 * usual[1]
