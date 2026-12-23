"""SGP4 propagator, TLE/OMM parsing, frames, passes and Doppler of the satellite app."""
import math

import numpy as np
import pytest

from websdr.apps.sat import orbit as ob

# Spacetrack Report #3 / Vallado SGP4-VER test case 00005 (near earth, e = 0.186) and its reference results
L1 = "1 00005U 58002B   00179.78495062  .00000023  00000-0  28098-4 0  4753"
L2 = "2 00005  34.2682 348.7242 1859667 331.7664  19.3264 10.82419157413667"
VECTORS = {     # tsince (min): x y z (km), vx vy vz (km/s)   -- from the SGP4-VER.TLE reference output
    0.0: (7022.46529266, -1400.08296755, 0.03995155, 1.893841015, 6.405893759, 4.534807250),
    360.0: (-7154.03120202, -3783.17682504, -3536.19412294, 4.741887409, -4.151817765, -2.093935425),
    720.0: (-7134.59340119, 6531.68641334, 3260.27186483, -4.113793027, -2.911922039, -2.557327851),
    1080.0: (5568.53901181, 4492.06992591, 3863.87641983, -4.209106476, 5.159719888, 2.744852980),
}
# classic ISS element set from the Spacetrack documentation (epoch 2008-09-20): only used for geometry sanity
ISS = ("1 25544U 98067A   08264.51782528 -.00002182  00000-0 -11606-4 0  2927",
       "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537")


def test_sgp4_reference_vectors():
    s = ob.Sgp4(ob.parse_tle(L1, L2))
    for t, ref in VECTORS.items():
        r, v = s.propagate(t)
        assert np.allclose(r, ref[:3], atol=2e-6), t         # reference results have 8 decimals; we agree to ~1e-6 km
        assert np.allclose(v, ref[3:], atol=2e-8), t


def test_sgp4_matches_pip_package_oracle():
    api = pytest.importorskip("sgp4.api")
    for l1, l2 in ((L1, L2), ISS):
        ref = api.Satrec.twoline2rv(l1, l2)
        mine = ob.Sgp4(ob.parse_tle(l1, l2))
        for t in (0.0, 17.5, 90.0, 600.0, 1440.0, 2880.0):
            e, r, v = ref.sgp4_tsince(t)
            assert e == 0
            rr, vv = mine.propagate(t)
            assert np.allclose(rr, r, atol=1e-6) and np.allclose(vv, v, atol=1e-9)


def test_sgp4_against_independent_two_body_j2_integration():
    """Second, independent calculation: RK4 of two-body + J2 from SGP4's own state must stay within a few km for an orbit."""
    sat = ob.Sgp4(ob.parse_tle(*ISS))
    r0, v0 = (np.array(x) for x in sat.propagate(0.0))

    def acc(r):
        x, y, z = r
        d = np.linalg.norm(r)
        k = -ob.MU / d ** 3
        j = 1.5 * ob.J2 * ob.MU * ob.RE ** 2 / d ** 5
        zz = 5 * z * z / d ** 2
        return k * r + j * np.array([-x * (1 - zz), -y * (1 - zz), -z * (3 - zz)])

    r, v, h = r0.copy(), v0.copy(), 5.0
    for _ in range(int(90 * 60 / h)):
        k1r, k1v = v, acc(r)
        k2r, k2v = v + 0.5 * h * k1v, acc(r + 0.5 * h * k1r)
        k3r, k3v = v + 0.5 * h * k2v, acc(r + 0.5 * h * k2r)
        k4r, k4v = v + h * k3v, acc(r + h * k3r)
        r, v = r + h / 6 * (k1r + 2 * k2r + 2 * k3r + k4r), v + h / 6 * (k1v + 2 * k2v + 2 * k3v + k4v)
    sgp, _ = sat.propagate(90.0)
    assert np.linalg.norm(r - np.array(sgp)) < 40.0           # J3/J4/drag and short-period terms: tens of km at most


def test_orbit_physical_sanity():
    el = ob.parse_tle(*ISS)
    s = ob.Sgp4(el)
    for t in np.linspace(0, 200, 25):
        r, v = s.propagate(float(t))
        alt = np.linalg.norm(r) - 6371.0
        assert 330 < alt < 440
        assert 7.5 < np.linalg.norm(v) < 7.8
    # finite-difference velocity agrees with the analytic one
    r1, _ = s.propagate(10.0)
    r2, _ = s.propagate(10.0 + 1.0 / 60.0)
    _, v = s.propagate(10.0 + 0.5 / 60.0)
    assert np.allclose((np.array(r2) - np.array(r1)), np.array(v) * 1.0, atol=0.05)


def test_deep_space_is_refused_not_wrong():
    # a 12 h Molniya-like orbit: period > 225 min
    el = ob.parse_tle("1 11801U          80230.29629788  .01431103  00000-0  14311-1        13",
                      "2 11801  46.7916 230.4354 7318036  47.4722  10.4117  2.28537848    13", verify=False)
    with pytest.raises(ob.DeepSpaceError):
        ob.Sgp4(el)


def test_tle_parsing_and_checksum():
    el = ob.parse_tle(L1, L2, "VANGUARD")
    assert el.catnr == 5 and el.name == "VANGUARD"
    assert el.epoch_dt.year == 2000 and el.epoch_dt.month == 6 and el.epoch_dt.day == 27
    assert abs(el.ecco - 0.1859667) < 1e-9 and abs(el.bstar - 0.28098e-4) < 1e-12
    bad = L1[:-1] + "9"
    with pytest.raises(ob.OrbitError):
        ob.parse_tle(bad, L2)
    with pytest.raises(ob.OrbitError):
        ob.parse_tle(L1, "2 00006" + L2[7:])
    els = ob.parse_tle_text(f"VANGUARD 1\n{L1}\n{L2}\njunk\n{ISS[0]}\n{ISS[1]}\n")
    assert [e.catnr for e in els] == [5, 25544] and els[0].name == "VANGUARD 1"


def test_omm_json_and_six_digit_catalogue_numbers():
    omm = {"OBJECT_NAME": "TEST SAT", "NORAD_CAT_ID": 123456, "EPOCH": "2026-12-20T12:00:00.000000", "MEAN_MOTION": 15.2,
           "ECCENTRICITY": 0.0006, "INCLINATION": 98.7, "RA_OF_ASC_NODE": 100.0, "ARG_OF_PERICENTER": 90.0,
           "MEAN_ANOMALY": 10.0, "BSTAR": 0.0001}
    el = ob.from_omm(omm)
    assert el.catnr == 123456 and el.source == "omm" and abs(el.period_min - 1440 / 15.2) < 1e-6
    r, _ = ob.Sgp4(el).propagate(30.0)
    assert 6700 < np.linalg.norm(r) < 7300
    with pytest.raises(ob.OrbitError):
        ob.from_omm({"NORAD_CAT_ID": 1})


def test_frames_roundtrip_and_look_angles():
    for lat, lon, alt in ((40.4, -3.7, 0.65), (-33.9, 151.2, 0.02), (89.0, 10.0, 0.0)):
        p = ob.geodetic_to_ecef(lat, lon, alt)
        la, lo, al = ob.ecef_to_geodetic(p)
        assert abs(la - lat) < 1e-7 and abs(lo - lon) < 1e-7 and abs(al - alt) < 1e-6
    obs = ob.Observer(40.0, -3.0, 600.0)
    up = ob.geodetic_to_ecef(40.0, -3.0, 600.0 / 1000 + 500.0)          # 500 km straight above
    az, el, rng, rr = obs.look(up, (0, 0, 0))
    assert abs(el - 90) < 0.01 and abs(rng - 500) < 0.01
    east = ob.geodetic_to_ecef(40.0, -2.0, 0.0)
    az, el, _, _ = obs.look(east, (0, 0, 0))
    assert 85 < az < 95 and el < 0
    assert abs(ob.gmst(946728000.0) - 4.894961212823756) < 1e-6        # J2000.0 (2000-01-01 12:00 UT)


def test_passes_over_madrid():
    sat = ob.Satellite.from_tle(*ISS, name="ISS")
    obs = ob.Observer(40.4, -3.7, 650.0)
    t0 = sat.el.epoch + 3600.0
    ps = ob.predict_passes(sat, obs, t0, 48.0, min_el=10.0)
    assert 4 <= len(ps) <= 16
    for p in ps:
        assert 10.0 <= p.max_el <= 90.0 and 60 <= p.duration <= 760
        assert p.aos < p.tca < p.los
        assert abs(sat.elevation(obs, p.aos)) < 0.2 and abs(sat.elevation(obs, p.los)) < 0.2     # horizon crossings
        assert sat.elevation(obs, p.tca) >= sat.elevation(obs, p.tca + 20) - 1e-6
        assert sat.elevation(obs, p.tca) >= sat.elevation(obs, p.tca - 20) - 1e-6
        assert 0 <= p.aos_az < 360
    assert all(a.aos < b.aos for a, b in zip(ps, ps[1:]))
    low = ob.predict_passes(sat, obs, t0, 48.0, min_el=0.0)
    assert len(low) >= len(ps)
    # a pass in progress at the start of the window is reported as such
    mid = ps[0].tca
    first = ob.predict_passes(sat, obs, mid, 1.0, min_el=0.0)[0]
    assert first.in_progress and first.aos == mid


def test_doppler_sign_and_size():
    sat = ob.Satellite.from_tle(*ISS, name="ISS")
    obs = ob.Observer(40.4, -3.7, 650.0)
    p = max(ob.predict_passes(sat, obs, sat.el.epoch + 3600, 48.0, min_el=30.0), key=lambda q: q.max_el)
    f0 = 145.8e6
    before = ob.doppler_shift_hz(f0, sat.look(obs, p.tca - 120)[3])
    at = ob.doppler_shift_hz(f0, sat.look(obs, p.tca)[3])
    after = ob.doppler_shift_hz(f0, sat.look(obs, p.tca + 120)[3])
    assert before > 1500 and after < -1500 and abs(at) < 600           # approaching: shifted up, receding: down
    assert abs(before) < f0 * 7.8 / ob.C_KMS
    assert ob.doppler_hz(f0, 0.0) == f0
    # the range rate returned by look() is the derivative of the range
    t = p.tca - 100
    r1, r2 = sat.look(obs, t - 0.5)[2], sat.look(obs, t + 0.5)[2]
    assert abs((r2 - r1) - sat.look(obs, t)[3]) < 0.01


def test_ground_track_and_sky_track():
    sat = ob.Satellite.from_tle(*ISS, name="ISS")
    gt = sat.ground_track(sat.el.epoch, sat.el.epoch + 5400, 60.0)
    assert len(gt) == 91 and all(abs(la) <= 52.0 and -180 <= lo <= 180 for _, la, lo in gt)
    assert 300 < sat.footprint_km(sat.el.epoch) < 3000
    obs = ob.Observer(40.4, -3.7)
    p = ob.predict_passes(sat, obs, sat.el.epoch + 3600, 24.0, min_el=15)[0]
    sk = ob.sky_track(sat, obs, p.aos, p.los, 30)
    assert len(sk) == 30 and abs(sk[0][2]) < 0.5 and max(e for _, _, e in sk) <= p.max_el + 0.1


def test_observer_validation():
    with pytest.raises(ob.OrbitError):
        ob.Observer(95.0, 0.0)
