"""Ground tracks of the satellites (map overlay) and the cache-revalidation / shared-tile-preference plumbing of the maps."""
from aiohttp.test_utils import TestClient, TestServer

from tests.test_sat_app import ISS, ISS_EPOCH, FixedClock, make, run


async def co_tracks(tmp_path):
    mgr, app, shell = make(tmp_path, demo=False, clock=FixedClock(ISS_EPOCH + 3600))
    async with TestClient(TestServer(shell)) as cl:
        await cl.post("/sat/api/tle", data=ISS)
        await cl.post("/sat/api/config", json={"sats": {"25544": {"enabled": True}}})
        d = await (await cl.get("/sat/api/tracks?minutes=100")).json()
        tr = next(t for t in d["tracks"] if t["catnr"] == 25544)
        pts, now = tr["points"], d["now"]
        assert pts[0][3] < now < pts[-1][3]                                   # past and future
        assert abs((pts[-1][3] - pts[0][3]) - (10 + 100) * 60) <= 30
        assert all(-90 <= p[0] <= 90 and -180 <= p[1] <= 180 for p in pts)
        assert all(p[2] == 0 for p in pts)                                    # no observer: nothing is "visible"
        assert max(abs(a[0]) for a in pts) > 45                              # ISS inclination 51.6 deg
        # with an observer under the track some points are above the horizon
        sub = next(p for p in pts if p[3] >= now)
        await cl.post("/sat/api/config", json={"observer": {"lat": sub[0], "lon": sub[1], "alt": 0}})
        d = await (await cl.get("/sat/api/tracks?minutes=100")).json()
        tr = next(t for t in d["tracks"] if t["catnr"] == 25544)
        assert any(p[2] == 1 for p in tr["points"]) and any(p[2] == 0 for p in tr["points"])
        d = await (await cl.get("/sat/api/tracks?minutes=junk")).json()      # bad value falls back to the default
        assert d["tracks"]


def test_tracks(tmp_path):
    run(co_tracks(tmp_path), 60)


async def co_static_revalidation(tmp_path):
    mgr, app, shell = make(tmp_path, demo=False)
    async with TestClient(TestServer(shell)) as cl:
        for path in ("/sat/", "/sat/static/sat.js", "/sat/static/sat.css", "/static/map.js", "/static/map.css", "/adsb/", "/aprs/"):
            r = await cl.get(path)
            if r.status == 404:                       # adsb/aprs are not mounted in this small shell
                continue
            assert r.headers.get("Cache-Control") == "no-cache", path


def test_static_files_are_revalidated(tmp_path):
    run(co_static_revalidation(tmp_path), 30)
