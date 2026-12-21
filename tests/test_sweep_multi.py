"""Spectrum analyzer with several receivers: partitioning, calibration, revoke / pick-up, live mode, follow companion."""
import asyncio
import json
import struct
import threading
import time

import numpy as np
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

import websdr.apps.sweep.app as sweep_app
from websdr.apps.sweep.app import SweepApp
from websdr.apps.sweep.dsp import (SweepPlan, choose_plan, estimate_offset_db, partition_steps, peak_offset_hz)
from websdr.apps.sweep.synth import Emitter
from websdr.device import DeviceManager

import sys, os
sys.path.insert(0, os.path.dirname(__file__))
from test_sweep import FS, Got, collect, make_manager, render, run


class Multi:
    def __init__(self, n, realtime=True, gains=None, install_extra=None):
        self.app = SweepApp(None)
        self.created = []

        def install(d):
            self.app.demo_install(d)
            if install_extra:
                install_extra(d)
        self.manager = make_manager(n, install, realtime, gains, self.created)
        self.app.manager = self.manager

    async def __aenter__(self):
        main = web.Application()
        main.add_subapp("/sweep/", self.app.subapp())
        self.client = TestClient(TestServer(main))
        await self.client.start_server()
        self.ws = await self.client.ws_connect("/sweep/ws")
        return self

    async def __aexit__(self, *exc):
        await self.ws.close()
        await self.app.shutdown()
        await self.client.close()

    async def until(self, cond, seconds=30, got=None):
        got = got or Got()
        await collect(self.ws, seconds, lambda g: cond(g), got)
        return got


class Fake:
    """Another app that wants a receiver."""
    id = "fake"

    def __init__(self):
        self.deactivated = False

    async def deactivate(self):
        self.deactivated = True


def last_state(g, **kw):
    for m in reversed(g.of("state")):
        if all(m.get(k) == v for k, v in kw.items()):
            return m
    return None


def w_line(frame):
    nb = struct.unpack_from("<I", frame, 21)[0]
    return -130 + 0.5 * np.frombuffer(frame, np.uint8, nb, 25), struct.unpack_from("<dd", frame, 5)


# ----------------------------------------------------------------------------------------------- pure DSP
def test_partition_balanced_contiguous_and_ordered():
    p = SweepPlan(430e6, 470e6, 5000, FS)
    for n in (1, 2, 3, 4):
        ch = partition_steps(p, n)
        flat = sorted(k for c in ch for k in c)
        assert flat == list(range(p.n_steps)) and len(ch) == n
        assert max(len(c) for c in ch) - min(len(c) for c in ch) <= 1
        for c in ch:
            assert max(c) - min(c) == len(c) - 1                 # contiguous in frequency
    il = partition_steps(SweepPlan(430e6, 470e6, 5000, FS, order="interleave"), 2)
    assert sorted(il[0]) == list(range(len(il[0]))) and il[0][:2] == [0, 2]


def test_choose_plan_modes():
    k, p, why = choose_plan(433e6, 436e6, 5000, FS, 2)
    assert k == "live" and p.n_steps == 2 and "continuous mode" in why and "2 receivers" in why
    assert choose_plan(433e6, 436e6, 5000, FS, 1)[0] == "sweep"
    assert choose_plan(433e6, 436e6, 5000, FS, 3, mode="sweep")[0] == "sweep"
    k, p, why = choose_plan(433e6, 440e6, 5000, FS, 2, mode="live")
    assert k == "sweep" and "does not fit" in why
    assert choose_plan(433e6, 434.5e6, 5000, FS, 1)[0] == "live"                # a single span: no need to sweep
    assert choose_plan(24e6, 1766e6, 100000, FS, 3)[0] == "sweep"


def test_offset_and_peak_estimators():
    rng = np.random.default_rng(1)
    a = rng.normal(-70, 2, 500)
    b = a + 5.0
    b[100:104] += 30                                       # a signal only one of them sees
    assert abs(estimate_offset_db(b, a) - 5.0) < 0.2
    iq = render(100e6, [(100e6 + 300e3, 0.1)], 1 << 16)
    f, snr = peak_offset_hz(iq, FS)
    assert abs(f - 300e3) < 100 and snr > 40
    assert peak_offset_hz(render(100e6, [], 1 << 16), FS) is None


# ----------------------------------------------------------------------------------------------- end to end
def test_two_and_three_receivers_partition_and_stitch_like_one():
    async def one(n):
        async with Multi(n, realtime=False) as e:
            await e.ws.send_json({"type": "range", "start_hz": 433e6, "stop_hz": 440e6, "bin_hz": 5000})
            await e.ws.send_json({"type": "sweep", "dwell_ms": 3, "settle_ms": 2})
            g = await e.until(lambda g: len(g.W) >= 8 and last_state(g, **{"range": None}) is None
                              and any(len(m["devices"]) == n and m["segments"] for m in g.of("state")), 40)
            st = [m for m in g.of("state") if len(m["devices"]) == n and m["segments"]][-1]
            w = [m for m in g.W if struct.unpack_from("<d", m, 5)[0] == 433e6][-1]
            line, (start, binhz) = w_line(w)
            return st, line, start, binhz, e.manager
    async def go():
        ref = await one(1)
        for n in (2, 3):
            st, line, start, binhz, mgr = await one(n)
            assert len(line) == len(ref[1]) and start == ref[2] and binhz == ref[3]
            assert st["steps"] == ref[0]["steps"] and st["mode"]["kind"] == "sweep"
            segs = st["segments"]
            assert abs(segs[0]["start_hz"] - 433e6) < 1 and segs[-1]["stop_hz"] >= 439.9e6
            assert len({s["slot"] for s in segs}) == n                     # every receiver measured a part
            assert len(segs) <= 2 * n and [s["slot"] for s in segs][0] == "demo0"     # contiguous chunks (a few steals at most)
            # same carriers in the same bins as the single receiver (433.4 MHz weak continuous carrier)
            k = int(round((433.4e6 - start) / binhz))
            assert np.argmax(line[k - 3:k + 4]) == np.argmax(ref[1][k - 3:k + 4])
            assert line[k - 3:k + 4].max() > np.median(line) + 15
            assert abs(np.median(line) - np.median(ref[1])) < 1.0
    run(go())


def test_calibration_recovers_injected_gain_difference():
    async def go():
        async with Multi(2, realtime=False, gains={1: 5.0}) as e:
            await e.ws.send_json({"type": "range", "start_hz": 433e6, "stop_hz": 440e6, "bin_hz": 5000})
            await e.ws.send_json({"type": "sweep", "dwell_ms": 3, "settle_ms": 2})
            g = await e.until(lambda g: len(g.W) >= 6 and any(
                len(m["devices"]) == 2 and abs(m["devices"][1]["offset_db"] - 5) < 1.0 and m["segments"] for m in g.of("state")), 40)
            st = [m for m in g.of("state") if len(m["devices"]) == 2 and m["segments"]][-1]
            assert abs(st["devices"][1]["offset_db"] - 5.0) < 0.6, st["devices"]
            assert st["devices"][0]["offset_db"] == 0.0
            # no step at the shard boundary: noise level just below and above it agree
            line, (start, binhz) = w_line([m for m in g.W if struct.unpack_from("<d", m, 5)[0] == 433e6][-1])
            bnd = int(round((st["segments"][1]["start_hz"] - start) / binhz))
            lo, hi = np.median(line[bnd - 80:bnd - 5]), np.median(line[bnd + 5:bnd + 80])
            assert abs(hi - lo) < 1.5, (lo, hi)
            # manual override wins, then clearing it goes back to the automatic value
            await e.ws.send_json({"type": "calibration", "slot": "demo1", "offset_db": 0.0})
            g2 = await e.until(lambda g: any(m["devices"] and m["devices"][-1]["offset_manual"] == 0.0 for m in g.of("state")), 10)
            assert last_state(g2)["devices"][1]["offset_db"] == 0.0
            await e.ws.send_json({"type": "calibration", "slot": "demo1", "offset_db": None})
            g3 = await e.until(lambda g: any(len(m["devices"]) == 2 and m["devices"][1]["offset_manual"] is None
                                             and abs(m["devices"][1]["offset_db"] - 5) < 1 for m in g.of("state")), 10)
            assert g3.of("state")
            # a second receiver sees the same carrier at the same frequency: ppm difference is measured (or None) and small
            pd = st["devices"][1]["ppm_diff"]
            assert pd is None or abs(pd) < 15
    run(go())


def test_revoke_mid_sweep_keeps_running_and_picks_the_receiver_up_again(monkeypatch=None):
    old = sweep_app.POLL_SECONDS
    sweep_app.POLL_SECONDS = 0.4
    async def go():
        async with Multi(3, realtime=True) as e:
            await e.ws.send_json({"type": "range", "start_hz": 100e6, "stop_hz": 160e6, "bin_hz": 10000})
            await e.ws.send_json({"type": "sweep", "dwell_ms": 3, "settle_ms": 2})
            g = await e.until(lambda g: g.P and any(len(m["devices"]) == 3 for m in g.of("state")), 40)
            assert last_state(g)["steps"] >= 30
            sid_before = struct.unpack_from("<I", g.P[-1], 1)[0]
            fake = Fake()
            slot = await e.manager.acquire(fake)                      # nothing free: an elastic lease is revoked first
            assert not fake.deactivated and e.app.status()["running"]
            assert slot.lease.app is fake and len(e.manager.holds(e.app)) == 2
            g = await e.until(lambda g: any(m["sweep_id"] > sid_before for m in g.of("state")) and any(
                len(m["devices"]) == 2 and m["sweep_id"] > sid_before for m in g.of("state")), 60, got=g)
            st = [m for m in g.of("state") if len(m["devices"]) == 2 and m["sweep_id"] > sid_before][-1]
            # the sweep during which the revoke happened completed with every bin measured (no interpolated hole)
            w = [m for m in g.W if struct.unpack_from("<I", m, 1)[0] == sid_before]
            assert w, "the interrupted sweep was lost"
            line, _ = w_line(w[0])
            assert np.isfinite(line).all() and np.std(np.diff(line)) < 12
            assert st["error"] is None and e.manager.owner is e.app
            # the receiver is released: the sweeper takes it back at some sweep boundary
            await e.manager.release(fake)
            g = await e.until(lambda g: any(len(m["devices"]) == 3 for m in g.of("state")) and any(
                len(m["devices"]) == 3 and m["segments"] and len({s["slot"] for s in m["segments"]}) == 3 for m in g.of("state")), 60)
            assert last_state(g, **{"error": None}) is not None
    try:
        run(go())
    finally:
        sweep_app.POLL_SECONDS = old


def test_live_mode_is_continuous_and_catches_short_bursts():
    def burst(d):
        d.extra_signals.append(lambda c, fs, idx, e=Emitter(434.4e6, 0.02, "cw", period=1.0, duty=0.04, phase=0.3): e.render(c, fs, idx))
    async def go():
        async with Multi(2, realtime=True, install_extra=burst) as e:
            await e.ws.send_json({"type": "range", "start_hz": 433e6, "stop_hz": 436e6, "bin_hz": 5000})
            g = await e.until(lambda g: any(m["mode"]["kind"] == "live" and len(m["devices"]) == 2 for m in g.of("state")), 20)
            st = last_state(g)
            assert st["mode"]["kind"] == "live" and "2 receivers" in st["mode"]["text"] and "continuous mode" in st["mode"]["text"]
            assert st["steps"] == 2 and st["bins"] == 641
            got = Got()
            await collect(e.ws, 5.0, None, got)
            lines = [w_line(m)[0] for m in got.W if struct.unpack_from("<d", m, 5)[0] == 433e6]
            rate = len(lines) / 5.0
            assert rate >= 15, rate
            st = last_state(got)
            assert st["gaps"] == 0 and st["sweeps_per_s"] >= 15 and st["progress"] >= 0
            sids = [struct.unpack_from("<I", m, 1)[0] for m in got.W]
            assert sids == list(range(sids[0], sids[0] + len(sids)))                 # no lost lines
            start, binhz = 433e6, w_line(got.W[0])[1][1]
            k = int(round((434.4e6 - start) / binhz))
            col = np.array([l[k - 1:k + 2].max() for l in lines])
            noise = np.median(np.array(lines))
            hot = col > noise + 15
            assert 3 <= hot.sum() <= len(lines) * 0.3, hot.sum()                         # a 40 ms burst per second never missed
            # the weak continuous carrier at 433.4 shows up on every line (100 % duty)
            k2 = int(round((433.4e6 - start) / binhz))
            c2 = np.array([l[k2 - 2:k2 + 3].max() for l in lines])
            assert (c2 > noise + 12).mean() > 0.95
            # seamless join of the two receivers' sub-spans
            sub = [s for s in st["segments"]]
            assert len({s["slot"] for s in sub}) == 2
            sw = np.array(lines)
            hs = [m for m in got.H] and got.H[-1]
            assert hs
    run(go())


def test_follow_companion_plays_the_tuned_frequency_and_yields_when_needed():
    async def go():
        async with Multi(3, realtime=True) as e:
            await e.ws.send_json({"type": "range", "start_hz": 430e6, "stop_hz": 470e6, "bin_hz": 10000})
            await e.until(lambda g: any(len(m["devices"]) == 3 for m in g.of("state")), 20)
            await e.ws.send_json({"type": "squelch", "db": -32})
            await e.ws.send_json({"type": "listen", "freq_hz": 145.5e6})            # NFM speech carrier of the demo device
            got = Got()
            await collect(e.ws, 4.0, None, got)
            ls = [m for m in got.of("listen") if m.get("active")]
            assert ls and ls[-1]["mode"] == "nfm" and abs(ls[-1]["freq_hz"] - 145.5e6) < 1
            frames = got.A
            assert len(frames) >= 25, len(frames)                                    # ~20 frames/s of 50 ms
            rate, ch = struct.unpack_from("<IB", frames[0], 1)
            assert rate == 48000 and ch == 1 and len(frames[0]) == 6 + 2400 * 2
            pcm = np.concatenate([np.frombuffer(f, "<i2", offset=6) for f in frames[-30:]]) / 32768.0
            assert np.sqrt((pcm ** 2).mean()) > 0.02
            st = last_state(got)
            assert len(st["devices"]) == 2 and st["listen"]["slot"] not in [d["slot"] for d in st["devices"]]
            assert len(e.manager.holds(e.app)) == 3
            # retune to an empty frequency: the squelch closes
            await e.ws.send_json({"type": "listen", "freq_hz": 146.2e6})
            await collect(e.ws, 1.2, None, Got())
            g2 = Got()
            await collect(e.ws, 2.0, None, g2)
            pcm2 = np.concatenate([np.frombuffer(f, "<i2", offset=6) for f in g2.A]) / 32768.0 if g2.A else np.zeros(1)
            assert np.sqrt((pcm2 ** 2).mean()) < 0.005
            # another app needs a receiver: the oldest elastic lease (a sweep shard) goes first, then the companion
            fake, fake2 = Fake(), Fake()
            await e.manager.acquire(fake)
            assert not fake.deactivated and e.app.follow is not None and len(e.app.shards) == 1
            await e.manager.acquire(fake2)
            assert not fake2.deactivated and not fake.deactivated
            g3 = await e.until(lambda g: any(m.get("active") is False for m in g.of("listen")), 10)
            assert e.app.follow is None and len(e.manager.holds(e.app)) == 1 and e.app.status()["running"]
            await e.ws.send_json({"type": "unlisten"})
    run(go())


def test_follow_needs_a_spare_receiver_and_wfm_audio_is_stereo_frames():
    async def go():
        async with Multi(1, realtime=True) as e:
            await e.until(lambda g: g.of("state") and g.of("state")[-1]["devices"], 10)
            await e.ws.send_json({"type": "listen", "freq_hz": 100.1e6})
            g = await e.until(lambda g: g.of("error"), 10)
            assert "receiver" in g.of("error")[0]["message"]
        async with Multi(2, realtime=True) as e:
            await e.ws.send_json({"type": "range", "start_hz": 430e6, "stop_hz": 470e6, "bin_hz": 10000})
            await e.until(lambda g: any(len(m["devices"]) == 2 for m in g.of("state")), 20)
            await e.ws.send_json({"type": "listen", "freq_hz": 100.1e6, "bandwidth_hz": 200000})
            g = Got()
            await collect(e.ws, 3.0, None, g)
            assert g.A and struct.unpack_from("<B", g.A[0], 5)[0] == 2
            assert last_state(g)["listen"]["mode"] == "wfm"
            assert len(last_state(g)["devices"]) == 1                              # the sweeper lent its second receiver
    run(go())


def test_no_leaked_devices_or_threads_after_deactivate():
    def sweepers():
        return [t.name for t in threading.enumerate() if t.name.startswith("sweep-")]
    async def go():
        async with Multi(3, realtime=True) as e:
            await e.ws.send_json({"type": "range", "start_hz": 430e6, "stop_hz": 450e6, "bin_hz": 5000})
            await e.until(lambda g: any(len(m["devices"]) == 3 for m in g.of("state")), 20)
            await e.ws.send_json({"type": "listen", "freq_hz": 145.5e6})
            await e.until(lambda g: any(m.get("active") for m in g.of("listen")), 10)
            assert sum(d._opened for d in e.created) == 3
            await e.app.deactivate()
            assert all(not d._opened for d in e.created)
            assert not e.manager.holds(e.app) and len(e.manager.free_slots()) == 3
            for _ in range(30):
                if not sweepers():
                    break
                await asyncio.sleep(0.1)
            assert sweepers() == []
            assert e.app.follow is None and not e.app.status()["running"]
    run(go())


def test_primary_preempted_stops_everything_cleanly():
    async def go():
        async with Multi(2, realtime=True) as e:
            await e.ws.send_json({"type": "range", "start_hz": 430e6, "stop_hz": 450e6, "bin_hz": 5000})
            await e.until(lambda g: any(len(m["devices"]) == 2 for m in g.of("state")), 20)
            f1, f2 = Fake(), Fake()
            await e.manager.acquire(f1)                    # takes the elastic one
            await e.manager.acquire(f2)                    # takes the primary: the sweeper is deactivated
            assert not e.app.status()["running"] and all(not d._opened for d in e.created)
            assert e.manager.holds(f1) and e.manager.holds(f2) and not e.manager.holds(e.app)
    run(go())
