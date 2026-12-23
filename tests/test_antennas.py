"""Antennas app: the thin-wire solver against textbook and published values, every design type, the calculator, the catalogue and the API."""
import asyncio
import json
import math

import numpy as np
import pytest
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.antennas import designs, station
from websdr.apps.antennas.analyse import Model, analyse, rational, swr, tune
from websdr.apps.antennas.app import AntennasApp
from websdr.apps.antennas.catalogue import MAX_ANTENNAS, Catalogue
from websdr.apps.antennas.designs import C0, PRESETS, TYPES, boom_correction, normalise, same_reactance
from websdr.apps.antennas.mom import Wires
from websdr.device import DeviceManager
from websdr.server import create_shell

F = C0                                                                    # one metre of wavelength


def solve(wires, ports=((0, 1),), seg=1 / 40, ground=False, sigma=None):
    m = Wires([(np.array(w, float), r) for w, r in wires], list(ports), seg, ground, sigma)
    Y, cur = m.solve(F)
    pin = 0.5 * Y[0, 0].real
    et, ep = m.far(cur[:, 0], F, np.radians(np.arange(0, 181, 1.0))[:, None], np.radians(np.arange(0, 360, 5.0))[None])
    gain = 10 * math.log10(4 * math.pi * (abs(et) ** 2 + abs(ep) ** 2).max() / pin)
    return 1 / Y[0, 0], gain, m.radiated(cur[:, 0], F) / pin, m.loss_power(cur[:, 0]) / pin


def half_wave(a, length=0.5, **k):
    return solve([([[0, 0, -length / 2], [0, 0, 0], [0, 0, length / 2]], a)], **k)


# ---------------------------------------------------------------- solver
def test_half_wave_dipole():
    """73.1 + j42.5 ohm and 2.15 dBi are the values for a sinusoidal current; a real thin wire tends to them slowly as it gets thinner."""
    z, gain, rad, _ = half_wave(1e-7)
    assert abs(z.real - 73.1) < 4 and abs(z.imag - 42.5) < 2
    assert abs(gain - 2.15) < 0.02
    assert abs(rad - 1) < 1e-3                                            # the pattern integrates to the power fed in
    re = [half_wave(a)[0].real for a in (1e-7, 1e-5, 1e-3)]
    assert re[0] < re[1] < re[2]


def test_converges_with_the_segmentation():
    a, b = half_wave(1e-4, seg=1 / 20)[0], half_wave(1e-4, seg=1 / 60)[0]
    assert abs(a - b) < 6


def test_short_dipole():
    """R = 20 (kh)^2 for a triangular current, 18.3 (kh)^2 with the true one (R. W. P. King); gain 1.76 dBi."""
    z, gain, _, _ = half_wave(1e-5, 0.05, seg=0.004)
    assert 18.2 < z.real / (math.pi * 0.05) ** 2 < 20
    assert abs(gain - 1.76) < 0.02


def test_monopole_over_ground_is_half_a_dipole():
    zd, gd, _, _ = half_wave(1e-4)
    zm, gm, rad, _ = solve([([[0, 0, 0], [0, 0, 0.25]], 1e-4)], [(0, 0)], ground=True)
    assert abs(zm - zd / 2) < 0.05
    assert abs(gm - gd - 3.01) < 0.01 and abs(rad - 1) < 1e-3


def test_resonance_shortens_with_thickness():
    lens = []
    for a in (1e-6, 1e-4, 1e-3, 5e-3):
        ls = np.linspace(0.44, 0.5, 13)
        x = [half_wave(a, l, seg=1 / 30)[0].imag for l in ls]
        lens.append(float(np.interp(0, x, ls)))
    assert all(p > q for p, q in zip(lens, lens[1:]))
    assert 0.47 < lens[2] < 0.485 and lens[0] < 0.495


def test_reciprocity_and_far_mutual_coupling():
    m = Wires([(np.array([[0, 0, -.24], [0, 0, 0], [0, 0, .24]]), 1e-3), (np.array([[0.6, 0.2, -.1], [0.7, 0.2, .1], [0.6, 0.2, .3]]), 2e-3)], [(0, 1), (1, 1)], 1 / 30)
    Y, _ = m.solve(F)
    assert abs(Y[0, 1] - Y[1, 0]) < 1e-9 * abs(Y[0, 0]) and abs(Y[0, 1]) > 1e-5
    # mutual impedance of two parallel half-wave dipoles half a wave apart: -12.5 - j29.9 ohm (Balanis, fig. 8.21)
    m = Wires([(np.array([[x, 0, -.25], [x, 0, 0], [x, 0, .25]]), 1e-6) for x in (0, 0.5)], [(0, 1), (1, 1)], 1 / 40)
    z = np.linalg.inv(m.solve(F)[0])
    assert abs(z[0, 1] - (-12.5 - 29.9j)) < 3


def test_power_balance_with_lossy_wire():
    _, gain, rad, lost = half_wave(1e-5, 0.48, sigma=5.8e7)
    assert 0.02 < lost < 0.6
    assert abs(rad + lost - 1) < 2e-3


def test_folded_dipole_multiplies_by_four():
    s, L = 0.01, 0.47
    zf = solve([([[0, 0, 0], [0, L / 2, 0], [0, L / 2, s], [0, -L / 2, s], [0, -L / 2, 0], [0, 0, 0]], 5e-4)], [(0, 0)])[0]
    ze = half_wave(math.sqrt(5e-4 * s), L)[0]                               # equivalent radius of the pair
    assert zf.real == pytest.approx(4 * ze.real, rel=0.06)


def test_small_loop_radiation_resistance():
    r = 0.01
    a = np.linspace(-math.pi / 2, 1.5 * math.pi, 25)
    z, gain, _, _ = solve([([[0, r * math.cos(t), r * math.sin(t)] for t in a], 1e-4)], [(0, 0)])
    assert z.real == pytest.approx(31171 * (math.pi * r * r) ** 2, rel=0.04)
    assert abs(gain - 1.76) < 0.15


@pytest.mark.parametrize("n", [3, 5, 6, 12])
def test_nbs_yagi_gain(n):
    """Within 0.5 dB of the gain measured by NBS (TN 688, table 1), with the element diameter of the table."""
    r = analyse("yagi", 400e6, {"elements": n, "rule": "NBS", "d_mm": 0.0085 * C0 / 400e6 * 1000})
    assert abs(r["gain_dbi"] - (designs.NBS[n][1] + 2.15)) < 0.5
    assert abs(r["z"][1]) < 1 and r["front_back_db"] > 8


def test_element_length_against_nbs_figure_9():
    # read off curve C of figure 9 (director of 0.424 at d = 0.0085)
    for d, want in ((0.0022, 0.4465), (0.0043, 0.442), (0.017, 0.408)):
        assert abs(same_reactance(0.424, 0.0085, d) - want) < 0.006


def test_boom_correction_matches_the_dk7zb_table():
    lam = C0 / 145e6
    assert boom_correction(0.02, lam, "insulated / plastic boom") == 0
    full = boom_correction(0.02, lam, "through metal boom, in contact")
    assert full * 1000 == pytest.approx(2 * (12.5975 - 114.5 * 0.02 / lam) * (0.02 / lam) ** 2 * lam * 1000) and 4 < full * 1000 < 6
    assert boom_correction(0.02, lam, "through metal boom, insulated") == pytest.approx(full / 2)


def test_moxon_is_near_50_ohm_with_a_good_front_to_back():
    r = analyse("moxon", 145e6)
    assert r["match"][0]["swr"] < 1.4 and r["front_back_db"] > 18 and 5.5 < r["gain_dbi"] < 6.6


@pytest.mark.parametrize("kind", ["qfh", "turnstile", "helix"])
def test_circular_types_have_the_right_hand(kind):
    for hand, other in (("RHCP", "LHCP"), ("LHCP", "RHCP")):
        r = analyse(kind, 1.5e9, {"hand": hand, "d_mm": 1})
        assert r["peak_el"] > 60 and r["axial_ratio_db"] < 3.5
        top = 90 // r["pattern"]["step"]
        assert r["pattern"]["el_co"][top] - r["pattern"]["el_cx"][top] > 12


def test_helix_hand_is_that_of_the_screw():
    """A right-handed screw going up radiates RHCP along its axis (Kraus): fixes the sign convention used for all the types."""
    m = Model("helix", 1.5e9, normalise("helix", 1.5e9, {"d_mm": 1})[0])
    p = m.w.a[2:8]
    assert np.cross(p[1] - p[0], p[2] - p[1])[2] > 0 and p[1][2] > p[0][2]


def test_rational_fit_follows_a_narrow_resonance():
    x = np.linspace(400, 460, 17)
    fn = lambda f: 50 + 2j * (f - 430) + 300 / (1 + 1j * (f - 441.3) / 1.5)
    xx = np.linspace(400, 460, 301)
    assert abs(rational(x, fn(x), xx) - fn(xx)).max() < 0.01
    r = analyse("yagi", 433.92e6)
    m, sw = Model("yagi", 433.92e6, r["params"]), r["sweep"]
    for i in (11, 50, 77):
        assert abs(m.at(sw["f"][i])[0] - complex(sw["r"][i], sw["x"][i])) < 0.5


# ---------------------------------------------------------------- designs
@pytest.mark.parametrize("kind", list(TYPES))
def test_every_type_gives_sane_results_that_scale(kind):
    res = []
    for f, d in ((150e6, 4.0), (300e6, 2.0)):
        p = {"h_mm": 1200e6 / f} if kind == "patch" else {"d_mm": d}
        for k, v in (("spacing_mm", 24.0), ("loop_mm", 100.0)):
            if k in TYPES[kind][2]:
                p[k] = v * 150e6 / f
        if kind == "collinear":
            p = {}
        r = analyse(kind, f, p, preset="2m")
        json.dumps(r, allow_nan=False)
        assert r["z"][0] > 5 and 0 < r["efficiency"] <= 1 and -45 < r["gain_dbi"] < 13
        assert r["dims"] and r["notes"] and r["drawing"]["lines"] and r["suitability"]["rating"] in ("good", "fair", "poor")
        assert all(x["mm"] is None or 0 <= x["mm"] < 9 * r["wavelength_mm"] for x in r["dims"])
        if r["quality"]:
            assert abs(r["quality"]["power_balance"] - 1) < 0.005
        assert r["method"] == ("estimate" if kind in ("patch", "discone", "smallloop") else "simulated")
        res.append(r)
    if kind != "five8":                                                   # (its list has a coil described in words)
        for a, b in zip(res[0]["dims"], res[1]["dims"]):
            if a["mm"]:
                assert b["mm"] == pytest.approx(a["mm"] / 2, rel=0.02, abs=0.11), a["label"]
    assert res[0]["gain_dbi"] == pytest.approx(res[1]["gain_dbi"], abs=2.0 if kind == "smallloop" else 0.3)


@pytest.mark.parametrize("kind", [k for k, t in TYPES.items() if t[3]])
def test_tuning(kind):
    f = 145e6
    p = normalise(kind, f, {})[0]
    t = tune(kind, f, p)
    z = Model(kind, f, {**p, **t}).at(f)[0]
    if "tap_pct" in t:
        assert swr(z, 50) < 1.15
    else:
        assert abs(z.imag) < 1
    assert 0.85 < t["trim"] < 1.15


def test_ground_and_mounting():
    free = analyse("dipole", 145e6)
    low = analyse("dipole", 145e6, {"env": "perfect ground", "height_m": C0 / 145e6 / 2})
    assert low["gain_dbi"] - free["gain_dbi"] > 4 and 20 < low["peak_el"] < 40       # half a wave high: 30 degrees
    v = analyse("dipole", 145e6, {"mount": "vertical"})
    assert v["polarisation"] == "vertical" and v["cover"][0]["max"] - v["cover"][0]["min"] < 0.01
    gp = analyse("gp", 145e6, {"ground": "metal sheet"})
    assert gp["z"][0] == pytest.approx(36, abs=3) and gp["gain_dbi"] == pytest.approx(5.15, abs=0.1)


def test_suitability():
    assert analyse("qfh", 137.5e6, {}, False, "meteor")["suitability"]["rating"] == "good"
    assert analyse("qfh", 137.5e6, {"hand": "LHCP"}, False, "meteor")["suitability"]["rating"] == "poor"
    assert analyse("dipole", 1090e6, {}, False, "adsb")["suitability"]["rating"] == "poor"            # horizontal
    assert analyse("gp", 1090e6, {}, True, "adsb")["suitability"]["rating"] == "good"
    assert analyse("dipole", 145e6)["suitability"] is None
    for p in PRESETS:
        assert p[3] <= p[2] <= p[4]


@pytest.mark.parametrize("args", [
    ("nope", 1e8, {}), (["x"], 1e8, {}), ("dipole", "145", {}), ("dipole", float("nan"), {}), ("dipole", True, {}), ("dipole", 1e5, {}), ("dipole", 1e11, {}),
    ("dipole", 1e8, []), ("dipole", 1e8, {"d_mm": "4"}), ("dipole", 1e8, {"d_mm": float("inf")}), ("dipole", 1e8, {"d_mm": -1}), ("dipole", 5e9, {"d_mm": 50}),
    ("dipole", 1e8, {"mount": "sideways"}), ("dipole", 1e8, {"mount": ["horizontal"]}), ("yagi", 1e8, {"elements": 4.5}), ("yagi", 1e8, {"elements": 200}),
    ("yagi", 1e8, {"elements": 4, "rule": "NBS"}), ("folded", 1e8, {"spacing_mm": 4, "d_mm": 4}), ("dipole", 5e9, {"env": "perfect ground", "height_m": 90}),
    ("smallloop", 5e8, {"loop_mm": 500}), ("patch", 5e9, {"h_mm": 30})])
def test_bad_designs(args):
    with pytest.raises(ValueError):
        analyse(*args)


def test_untunable_type_refuses():
    with pytest.raises(ValueError):
        analyse("discone", 1e8, {}, True)


# ---------------------------------------------------------------- station
def test_station_arithmetic():
    assert station.fspl_db(1000, 100e6) == pytest.approx(72.44, abs=0.02)
    assert station.horizon_km(100, 0) == pytest.approx(41.2)
    g, nf = station.cascade([(20, 1), (-10, 10), (0, 6)])                   # 1.259 + 9/100 + (3.98 - 1)/10
    assert g == pytest.approx(10) and nf == pytest.approx(10 * math.log10(1.2589 + 0.09 + 0.2981), abs=0.001)
    for name, mhz, db in (("LMR-400", 900, 12.8), ("LMR-240", 450, 17.3), ("RG-58", 450, 34.8), ("RG-316", 400, 57.4), ("Aircell 7", 432, 14.1)):
        assert station.coax_db(name, 100, mhz * 1e6) == pytest.approx(db, rel=0.05)
    loss, bp = station.two_ray_db(20000, 10, 2, 145e6)
    assert loss == pytest.approx(40 * math.log10(20000) - 20 * math.log10(20)) and 100 < bp < 150


def test_station_result():
    r = station.station({"freq_hz": 1090e6, "coax": "RG-58", "length_m": 20, "noise": "quiet rural"})
    none, mast, rx = r["chains"]
    assert mast["nf_db"] < rx["nf_db"] < none["nf_db"] and mast["floor_dbm"] < rx["floor_dbm"]
    city = station.station({"freq_hz": 100e6, "length_m": 5, "noise": "city"})
    assert "only" in city["advice"]                                       # external noise dominates: no gain from an amplifier
    sat = station.station({"distance_km": 800, "remote_height_m": 8e5})
    assert sat["link"]["horizon_km"] is None and not sat["link"]["beyond_horizon"]
    for bad in ({"coax": "wet string"}, {"coax": []}, {"length_m": -1}, {"freq_hz": "x"}, {"distance_km": 0}, {"noise": None}):
        with pytest.raises(ValueError):
            station.station(bad)


# ---------------------------------------------------------------- catalogue
ANT = {"name": "Discone (roof)", "type": "Discone", "lo_mhz": 100, "hi_mhz": 800, "gain_dbi": 2.0, "polarisation": "vertical", "cable": "RG-58",
       "cable_m": 10, "cable_loss_db": 2, "lna_gain_db": None, "lna_nf_db": None, "notes": "café\nwest", "junk": 1,
       "design": {"type": "discone", "freq_hz": 1e8, "params": {"d_mm": 3}}}


def test_catalogue_round_trip(tmp_path):
    p = tmp_path / "sub" / "antennas.json"
    c = Catalogue(p)
    a, b = c.add(ANT), c.add(ANT)
    assert a["id"] == "discone-roof" and b["id"] != a["id"] and "junk" not in a
    c.update(b["id"], {"name": "Other", "lo_mhz": 50})
    again = Catalogue(p)
    assert again.list() == c.list() and again.problem is None
    assert again.get(b["id"])["lo_mhz"] == 50 and again.get(b["id"])["design"]["params"] == {"d_mm": 3}
    d = Catalogue()
    assert d.load(json.loads(json.dumps(c.export()))) == 2 and d.list() == c.list()
    assert d.load(c.export()) == 2 and len(d.items) == 2                  # same ids: updated, not duplicated
    d.load([{**ANT, "id": "../x"}], replace=True)
    assert [x["id"] for x in d.list()] == ["discone-roof"]
    c.remove(a["id"])
    assert len(Catalogue(p).items) == 1 and [x.name for x in p.parent.iterdir()] == ["antennas.json"]


@pytest.mark.parametrize("text", ["{broken", "[]", '{"antennas": 3}', "\x00", '{"antennas": [{"id": "a"}, 7, null]}'])
def test_damaged_file_is_kept_aside(tmp_path, text):
    p = tmp_path / "antennas.json"
    p.write_text(text)
    c = Catalogue(p)
    assert c.items == {} and c.problem
    c.add(ANT)
    kept = [x for x in tmp_path.iterdir() if "damaged" in x.name]
    assert len(kept) == 1 and kept[0].read_text() == text and len(Catalogue(p).items) == 1


def test_a_bad_entry_does_not_lose_the_others(tmp_path):
    p = tmp_path / "antennas.json"
    p.write_text(json.dumps({"antennas": [{**ANT, "id": "ok"}, {**ANT, "id": "bad", "lo_mhz": 900}]}))
    c = Catalogue(p)
    assert list(c.items) == ["ok"] and c.problem


@pytest.mark.parametrize("change", [{"name": ""}, {"name": 5}, {"name": "x" * 61}, {"notes": "x" * 1001}, {"lo_mhz": None}, {"lo_mhz": 900}, {"hi_mhz": "800"},
                                    {"gain_dbi": 1e9}, {"gain_dbi": True}, {"cable_m": -1}, {"polarisation": "diagonal"}, {"polarisation": []}, {"design": {"type": "x"}}, {"design": 3}])
def test_catalogue_validation(change):
    c = Catalogue()
    with pytest.raises(ValueError):
        c.add({**ANT, **change})
    with pytest.raises(ValueError):
        c.load([ANT, {**ANT, **change}])
    assert not c.items                                                    # an import is all or nothing


def test_catalogue_limit_and_failed_write(tmp_path):
    c = Catalogue()
    c.load([ANT] * MAX_ANTENNAS)
    with pytest.raises(ValueError):
        c.add(ANT)
    with pytest.raises(ValueError):
        c.load([ANT])
    blocked = tmp_path / "file"
    blocked.write_text("")
    d = Catalogue(blocked / "antennas.json")
    with pytest.raises(OSError):
        d.add(ANT)
    assert not d.items


def test_default_path_and_demo(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert AntennasApp(None).catalogue.path == tmp_path / "websdr" / "antennas.json"
    assert AntennasApp(None, demo=True).catalogue.path is None


# ---------------------------------------------------------------- HTTP
def test_http(tmp_path):
    async def go():
        m = DeviceManager.demo(1)
        app = AntennasApp(m, path=tmp_path / "a.json")
        c = TestClient(TestServer(create_shell([app], m)))
        await c.start_server()

        async def call(method, path, status=200, **k):
            r = await c.request(method, "/antennas/" + path, **k)
            assert r.status == status, await r.text()
            return await r.json()
        try:
            r = await c.get("/antennas/")
            assert r.status == 200 and "Antennas" in await r.text()
            assert (await c.get("/antennas/static/antennas.js")).status == 200
            info = await call("GET", "api/info")
            assert {t["id"] for t in info["types"]} == set(TYPES) and info["presets"] and "RG-58" in info["coax"]
            r = await call("POST", "api/design", json={"type": "dipole", "freq_hz": 145e6, "params": {}, "tune": True, "preset": "2m"})
            assert abs(r["z"][1]) < 1 and "trim" in r["tuned"]
            assert "error" in await call("POST", "api/design", 400, json={"type": "dipole", "freq_hz": "x"})
            assert "error" in await call("POST", "api/design", 400, json={"type": "dipole", "freq_hz": 1e8, "params": {"d_mm": {}}})
            for body in ("{", "[1]", "null", '"x"'):
                await call("POST", "api/design", 400, data=body)
                await call("POST", "api/antennas", 400, data=body)
            assert (await call("POST", "api/station", json={}))["coax_db"] > 0
            await call("POST", "api/station", 400, json={"length_m": 1e9})
            a = await call("POST", "api/antennas", 201, json=ANT)
            assert (await call("GET", "api/antennas/" + a["id"]))["name"] == ANT["name"]
            assert (await call("PUT", "api/antennas/" + a["id"], json={"gain_dbi": 3}))["gain_dbi"] == 3
            await call("PUT", "api/antennas/" + a["id"], 400, json={"gain_dbi": "3"})
            await call("PUT", "api/antennas/nope", 404, json={})
            out = await call("GET", "api/export")
            assert (await call("POST", "api/import", json=out))["imported"] == 1
            await call("POST", "api/import", 400, json={"x": 1})
            await call("POST", "api/import", 413, data="x" * 600_000)
            await call("DELETE", "api/antennas/" + a["id"])
            await call("DELETE", "api/antennas/" + a["id"], 404)
            assert (await call("GET", "api/antennas")) == {"antennas": [], "problem": None, "saved": True}
            assert app.status() == {"running": False} and not m.holds(app)
            await app.activate()
            await app.deactivate()
            assert not m.holds(app)
            with pytest.raises(NotImplementedError):
                app.make_instance(2)
        finally:
            await c.close()
    asyncio.run(go())
