"""CelesTrak element-set store: fixtures only, no network (the HTTP test talks to a local server)."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from websdr.apps.sat import tle as T
from websdr.apps.sat.orbit import OrbitError

ISS = ("ISS (ZARYA)", "1 25544U 98067A   08264.51782528 -.00002182  00000-0 -11606-4 0  2927",
       "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537")
V1 = ("VANGUARD 1", "1 00005U 58002B   00179.78495062  .00000023  00000-0  28098-4 0  4753",
      "2 00005  34.2682 348.7242 1859667 331.7664  19.3264 10.82419157413667")


def omm(catnr, name, epoch="2026-12-20T12:00:00.000000"):
    return {"OBJECT_NAME": name, "NORAD_CAT_ID": catnr, "EPOCH": epoch, "MEAN_MOTION": 14.2, "ECCENTRICITY": 0.0007,
            "INCLINATION": 98.5, "RA_OF_ASC_NODE": 10.0, "ARG_OF_PERICENTER": 80.0, "MEAN_ANOMALY": 20.0, "BSTAR": 0.0}


class Fake:
    """Records every URL; answers from a dict keyed by (kind, value, format)."""

    def __init__(self, answers):
        self.answers, self.urls = answers, []

    def __call__(self, url, timeout):
        self.urls.append(url)
        q = dict(p.split("=") for p in url.split("?")[1].split("&"))
        key = ("GROUP", q["GROUP"], q["FORMAT"]) if "GROUP" in q else ("CATNR", q["CATNR"], q["FORMAT"])
        a = self.answers.get(key)
        if isinstance(a, Exception):
            raise a
        if a is None:
            return b"[]" if q["FORMAT"] == "json" else b"No GP data found"
        return a if isinstance(a, bytes) else a.encode()


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def tle_text(*sets):
    return "\n".join("\n".join(s) for s in sets) + "\n"


def test_urls_follow_the_documented_form():
    assert T.url_for(catnr=25544) == "https://celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=tle"
    assert T.url_for(catnr=123456, fmt="json").endswith("CATNR=123456&FORMAT=json")
    assert T.url_for(group="weather", fmt="json").endswith("GROUP=weather&FORMAT=json")


def test_group_request_then_catnr_fallbacks_and_cache(tmp_path):
    clk = Clock()
    f = Fake({("GROUP", "weather", "json"): json.dumps([omm(57166, "METEOR-M2 3"), omm(59051, "METEOR-M2 4")]),
              ("CATNR", "25544", "tle"): tle_text(ISS)})
    st = T.TleStore(tmp_path, f, clk)
    res = st.refresh({57166: "weather", 59051: "weather", 25544: None})
    assert res["ok"] == [25544, 57166, 59051] and not res["missing"] and res["error"] is None
    assert len(f.urls) == 2                                  # ONE grouped request + one single request
    assert st.elements(57166).name == "METEOR-M2 3" and st.elements(25544).catnr == 25544
    # a new store reads the cache without any network
    st2 = T.TleStore(tmp_path, Fake({}), clk)
    assert st2.elements(59051) is not None
    info = st2.info([25544, 57166, 99999])
    assert info["sats"]["99999"] is None and info["sats"]["25544"]["origin"] == "celestrak"
    assert info["sats"]["57166"]["age_h"] == 0.0


def test_six_digit_catalogue_number_uses_json(tmp_path):
    f = Fake({("CATNR", "123456", "json"): json.dumps([omm(123456, "BIG NUMBER")])})
    st = T.TleStore(tmp_path, f, Clock())
    assert st.refresh({123456: None})["ok"] == [123456]
    assert f.urls[0].endswith("FORMAT=json") and st.elements(123456).source == "omm"


def test_tle_failure_falls_back_to_json(tmp_path):
    f = Fake({("CATNR", "25544", "tle"): b"Invalid query", ("CATNR", "25544", "json"): json.dumps([omm(25544, "ISS")])})
    st = T.TleStore(tmp_path, f, Clock())
    assert st.refresh({25544: None})["ok"] == [25544]
    assert [u.split("FORMAT=")[1] for u in f.urls] == ["tle", "json"]


def test_rate_limit_is_respected_even_after_failures(tmp_path):
    clk = Clock()
    f = Fake({("GROUP", "stations", "json"): OSError("offline"), ("CATNR", "25544", "tle"): OSError("offline"),
              ("CATNR", "25544", "json"): OSError("offline")})
    st = T.TleStore(tmp_path, f, clk)
    r = st.refresh({25544: "stations"})
    assert r["ok"] == [] and r["error"] and not r["skipped"]
    n = len(f.urls)
    assert n <= 3                                            # offline: no hammering
    clk.t += 3600                                            # 1 h later: still inside the 2 h window
    r2 = st.refresh({25544: "stations"})
    assert r2["skipped"] and "2 h" in r2["error"] and len(f.urls) == n
    assert st.due([25544]) is False
    clk.t += 2 * 3600                                        # 3 h after the last attempt
    assert st.due([25544]) is True
    f.answers[("GROUP", "stations", "json")] = json.dumps([omm(25544, "ISS")])
    assert st.refresh({25544: "stations"})["ok"] == [25544]
    clk.t += 3 * 3600
    assert st.due([25544]) is False                          # fresh (< 12 h)
    clk.t += 13 * 3600
    assert st.due([25544]) is True


def test_offline_uses_cache_and_reports_age(tmp_path):
    clk = Clock()
    st = T.TleStore(tmp_path, Fake({("CATNR", "25544", "tle"): tle_text(ISS)}), clk)
    st.refresh({25544: None})
    clk.t += 30 * 3600
    off = T.TleStore(tmp_path, Fake({("CATNR", "25544", "tle"): OSError("no route")}), clk)
    r = off.refresh({25544: None})
    assert r["error"] and off.elements(25544) is not None           # cache still there
    info = off.info([25544])
    assert 29 < info["sats"]["25544"]["age_h"] < 31 and info["sats"]["25544"]["stale"] is True   # 2008 epoch
    assert info["last_error"]


def test_paste_text_and_json_and_errors(tmp_path):
    st = T.TleStore(tmp_path, Fake({}), Clock())
    added = st.add_text("junk line\n" + tle_text(ISS, V1))
    assert sorted(c for c, _ in added) == [5, 25544] and st.elements(5).name == "VANGUARD 1"
    assert st.info([25544])["sats"]["25544"]["origin"] == "user"
    assert st.add_text(json.dumps([omm(777, "JSON SAT")])) == [(777, "JSON SAT")]
    with pytest.raises(OrbitError):
        st.add_text("nothing useful here")
    with pytest.raises(OrbitError):
        st.add_text("[not json")
    # an older set never replaces a newer one
    newer = omm(777, "JSON SAT", "2027-01-01T00:00:00")
    st.add_text(json.dumps(newer))
    with pytest.raises(OrbitError):                                  # nothing newer: reported, nothing replaced
        st.add_text(json.dumps(omm(777, "JSON SAT", "2026-01-01T00:00:00")))
    assert st.elements(777).epoch_dt.year == 2027
    assert T.TleStore(tmp_path, Fake({}), Clock()).elements(25544) is not None          # persisted


def test_corrupt_cache_is_ignored(tmp_path):
    (tmp_path / "store.json").write_text("{not json")
    st = T.TleStore(tmp_path, Fake({}), Clock())
    assert st.sets == {} and st.due([25544])


def test_http_fetch_sends_only_the_generic_user_agent():
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            seen["headers"] = dict(self.headers)
            seen["path"] = self.path
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert T.http_fetch(f"http://127.0.0.1:{srv.server_port}/NORAD/elements/gp.php?CATNR=25544&FORMAT=tle", 5) == b"ok"
    finally:
        srv.shutdown()
    h = {k.lower(): v for k, v in seen["headers"].items()}
    assert h["user-agent"] == "websdr"
    assert not (set(h) - {"user-agent", "accept-encoding", "host", "connection"})      # no cookies, no identifiers


def test_http_fetch_timeout_is_an_oserror():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)                                                # accepts the connection, never answers
    try:
        t0 = time.time()
        with pytest.raises(OSError):
            T.http_fetch(f"http://127.0.0.1:{s.getsockname()[1]}/x", 0.5)
        assert time.time() - t0 < 3
    finally:
        s.close()
