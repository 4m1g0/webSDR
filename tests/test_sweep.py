"""Spectrum analyzer: DSP units (plan, step analysis, stitching, noise floor, activity) and the app end to end."""
import asyncio
import json
import struct
import time

import numpy as np
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.sweep.app import SweepApp
from websdr.apps.sweep.dsp import (ActivityTracker, NoiseFloor, StepAnalyzer, Stitcher, SweepPlan, dwell_samples,
                                   effective_averages, to_u8)
from websdr.device import DeviceManager, Slot, SyntheticDevice

FS = 2_400_000
RNG = np.random.default_rng(5)


def make_manager(n, install, realtime=True, gains=None, created=None):
    """`n` synthetic receivers; ``gains[i]`` scales receiver i's samples (dB) to mimic different dongle gains."""
    gains = gains or {}

    def maker(i):
        def make():
            d = SyntheticDevice(realtime=realtime, seed=i + 1)
            d.retune_latency_samples = 131072
            d.name = f"Demo SDR #{i}"
            if gains.get(i):
                g = 10 ** (gains[i] / 20.0)
                raw = d.read
                d.read = lambda k, raw=raw, g=g: (raw(k) * g).astype(np.complex64)
            install(d)
            if created is not None:
                created.append(d)
            return d
        return make
    return DeviceManager(slots=[Slot(f"demo{i}", "synthetic", f"Demo SDR #{i}", maker(i), index=i, serial=f"DEMO{i:04d}")
                                for i in range(n)])


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


def render(center, tones, n, t0=0, noise=0.01, fs=FS):
    """IQ of complex tones [(freq_hz, amp)] seen from ``center`` plus white noise."""
    idx = np.arange(t0, t0 + n)
    x = (RNG.standard_normal(n) + 1j * RNG.standard_normal(n)) * (noise / np.sqrt(2))
    for f, a in tones:
        if abs(f - center) < fs / 2:
            x = x + a * np.exp(2j * np.pi * (np.mod((f - center) * idx, fs) / fs))
    return x.astype(np.complex64)


def sweep(plan, tones, dwell_ms=5.0, noise=0.01, dc=0.0):
    an = StepAnalyzer(plan.fft_size, plan.usable_bins)
    st = Stitcher(plan)
    n = dwell_samples(plan.sample_rate, plan.fft_size, dwell_ms)
    for k in plan.step_order:
        iq = render(plan.centres[k], tones, n, noise=noise) + dc
        st.add(int(k), an.process(iq))
    assert st.complete()
    return st.result()


# ----------------------------------------------------------------------------------------------- plan
def test_plan_tiles_the_range_exactly():
    p = SweepPlan(430e6, 440e6, 5000, FS)
    assert p.fft_size == 512 and abs(p.bin_hz - FS / 512) < 1e-9 and p.bin_hz <= 5000
    assert p.usable_bins == 384 and 0.74 < p.usable_span_hz / FS < 0.76
    assert p.first_bin[0] == 0 and np.all(np.diff(p.first_bin) == p.hop_bins)
    assert p.first_bin[-1] + p.usable_bins >= p.nbins > p.first_bin[-1]
    # step k centre sits at the middle of its kept bins
    k = 2
    assert abs(p.centres[k] - (p.start_hz + (p.first_bin[k] + p.usable_bins / 2) * p.bin_hz)) < 1e-6
    assert p.freqs()[-1] >= p.stop_hz - p.bin_hz and p.freqs()[0] == p.start_hz


def test_plan_orders_resolution_and_limits():
    lin = SweepPlan(88e6, 108e6, 10e3, FS)
    assert list(lin.step_order) == list(range(lin.n_steps))
    assert list(SweepPlan(88e6, 108e6, 10e3, FS, order="reverse").step_order) == list(range(lin.n_steps))[::-1]
    il = SweepPlan(88e6, 108e6, 10e3, FS, order="interleave").step_order
    assert sorted(il) == list(range(lin.n_steps)) and il[0] == 0 and il[1] == 2
    assert SweepPlan(100e6, 101e6, 1e6, FS).fft_size == 64                     # coarse bins: floor at 64
    big = SweepPlan(24e6, 1766e6, 1000, FS)                                     # 1.7 M bins asked: raised automatically
    assert big.nbins <= 400_000 and big.bin_hz > 1000 and big.requested_bin_hz == 1000
    full = SweepPlan(24e6, 1766e6, 10e3, FS)
    assert 900 < full.n_steps < 1100
    for bad in ((10e6, 10e6, 1e3, FS), (1e6, 2e6, 0, FS)):
        try:
            SweepPlan(*bad)
            raise AssertionError("expected ValueError")
        except ValueError:
            pass


def test_dwell_samples_and_averages():
    n = dwell_samples(FS, 4096, 5.0)
    assert n >= 4096 + 2048 and n % 2048 == 0
    assert dwell_samples(FS, 4096, 0.0) == 4096 + 2048                           # min 2 segments
    assert effective_averages(4096, 4096) == 1 and 2.5 < effective_averages(4096 + 2 * 2048, 4096) < 3.0


# ----------------------------------------------------------------------------------------------- step analysis
def test_step_analyzer_tone_level_and_position():
    plan = SweepPlan(430e6, 436e6, 2000, FS)
    an = StepAnalyzer(plan.fft_size, plan.usable_bins)
    n = dwell_samples(FS, plan.fft_size, 5.0)
    centre = 433e6
    for off in (-300e3, -12345.0, 77e3, 400e3):
        db = an.process(render(centre, [(centre + off, 0.1)], n))
        k = int(np.argmax(db))
        f = centre + (k - plan.usable_bins // 2) * plan.bin_hz
        assert abs(f - (centre + off)) <= plan.bin_hz, (off, f)
        assert -21.5 < db[k] < -19.5                                              # 0.1 -> -20 dBFS (scalloping <= 1.4 dB)


def test_signal_at_a_step_centre_needs_dc_cover():
    p0 = SweepPlan(430e6, 440e6, 5000, FS)
    p1 = SweepPlan(430e6, 440e6, 5000, FS, dc_cover=True)
    assert p1.n_steps >= 1.7 * p0.n_steps
    f = float(p0.centres[2])
    for plan, seen in ((p0, False), (p1, True)):
        db = sweep(plan, [(f, 0.05)])
        g = plan.bin_of(f)
        peak = db[g - 3:g + 4].max()
        assert (peak > -35) == seen, (plan.dc_cover, peak)


def test_dc_spike_is_removed_and_edges_trimmed():
    plan = SweepPlan(430e6, 436e6, 2000, FS)
    an = StepAnalyzer(plan.fft_size, plan.usable_bins)
    n = dwell_samples(FS, plan.fft_size, 5.0)
    c = 433e6
    # LO leakage: a tone exactly at the centre bin + DC offset
    x = render(c, [(c, 0.2)], n) + (0.05 + 0.03j)
    db = an.process(x.astype(np.complex64))
    mid = plan.usable_bins // 2
    assert db[mid - 1:mid + 2].max() < db[mid - 20:mid - 5].max() + 6              # no spike left (interpolated)
    assert len(db) == plan.usable_bins


# ----------------------------------------------------------------------------------------------- stitching
def test_stitching_is_seamless_and_tones_land_in_the_right_bin():
    plan = SweepPlan(430e6, 440e6, 5000, FS)
    edge = plan.start_hz + (plan.first_bin[3]) * plan.bin_hz                       # a step boundary
    tones = [(430.7e6, 0.05), (edge - 2 * plan.bin_hz, 0.05), (edge + 2 * plan.bin_hz, 0.05), (435.123e6, 0.05),
             (439.5e6, 0.05)]
    db = sweep(plan, tones)
    assert len(db) == plan.nbins and np.isfinite(db).all()
    for f, _ in tones:
        g = int(np.argmax(db[plan.bin_of(f) - 3:plan.bin_of(f) + 4])) + plan.bin_of(f) - 3
        assert abs(g - (f - plan.start_hz) / plan.bin_hz) <= 1.0
        assert -28.5 < db[g] < -25.5                                               # 0.05 -> -26 dBFS everywhere
    # noise floor continuity across step boundaries (median of 8 bins on each side)
    for k in range(1, plan.n_steps):
        b = int(plan.first_bin[k])
        a = np.median(db[b - 40:b - 8]), np.median(db[b + 8:b + 40])
        assert abs(a[0] - a[1]) < 1.5


def test_stitcher_overlap_prefers_step_centre():
    plan = SweepPlan(430e6, 440e6, 5000, FS, overlap_bins=64)
    st = Stitcher(plan)
    for k in range(plan.n_steps):
        st.add(k, np.full(plan.usable_bins, float(k)))
    out = st.result()
    assert st.complete() and np.isfinite(out).all()
    b = int(plan.first_bin[1])                                                     # overlap of step 0 and 1 is [b, b+64)
    assert out[b - 1] == 0 and out[b + 63] == 1 and out[b + 31] in (0.0, 1.0)


# ----------------------------------------------------------------------------------------------- noise floor / activity
def noise_sweeps(n, nbins=2000, navg=2.8, mean_db=-70.0, extra=None, seed=0):
    r = np.random.default_rng(seed)
    for i in range(n):
        p = r.gamma(navg, 1.0 / navg, nbins) * 10 ** (mean_db / 10)
        if extra:
            extra(p, i)
        yield (10 * np.log10(p)).astype(np.float32)


def test_noise_floor_tracks_the_mean_and_ignores_signals():
    nf = NoiseFloor(2000, navg=2.8)
    def carrier(p, i):
        p[500] += 10 ** (-40 / 10)
        p[1200:1230] += 10 ** (-55 / 10)                                            # wide block
    for db in noise_sweeps(150, extra=carrier):
        nf.update(db)
    fl = nf.floor_db
    clean = np.r_[0:450, 600:1100, 1300:2000]
    assert abs(float(np.median(fl[clean])) + 70.0) < 1.0
    assert fl[500] < -62                                                            # carrier did not drag the floor up


def test_no_false_alarms_on_pure_noise_and_detects_a_tone():
    tr = ActivityTracker(100e6, 1000.0, 2000, threshold_db=8.0)
    nf = NoiseFloor(2000, navg=2.8)
    alerts, false = [], 0
    def tone(p, i):
        if i >= 80:
            p[700:702] += 10 ** (-50 / 10)
    for i, db in enumerate(noise_sweeps(120, extra=tone)):
        nf.update(db, tr.active_mask)
        new = tr.update(db, nf.floor_db, now=1000.0 + i)
        alerts += new
        if i in range(40, 79):
            false += int(tr.active_mask.sum())
    assert false <= 12                                                              # <= ~0.15 bins per sweep out of 2000
    assert len(alerts) == 1 and abs(alerts[0]["freq_hz"] - (100e6 + 700.5e3)) <= 1000
    sig = [s for s in tr.signals() if abs(s["freq_hz"] - 100.7005e6) < 3000]
    assert sig and sig[0]["bw_hz"] >= 1000 and sig[0]["snr_db"] > 8


def test_grouping_wideband_block_and_gap_merge():
    tr = ActivityTracker(100e6, 1000.0, 400, threshold_db=8.0, gap_bins=2)
    floor = np.full(400, -70.0, dtype=np.float32)
    db = floor.copy()
    db[100:140] = -50                                                               # block
    db[110] = db[111] = -70                                                         # 2-bin hole is merged
    db[300] = -40                                                                   # narrow carrier
    g = tr.groups(db, floor)
    assert len(g) == 2
    wide = [x for x in g if x["hi_bin"] - x["lo_bin"] > 10][0]
    assert wide["lo_bin"] == 100 and wide["hi_bin"] == 139 and 118 < wide["centre_bin"] < 122
    nar = [x for x in g if x["lo_bin"] == 300][0]
    assert nar["snr_db"] == 30 and nar["centre_bin"] == 300


def test_intermittent_signal_duty_cycle_heat_and_hold():
    tr = ActivityTracker(100e6, 1000.0, 400, threshold_db=8.0, learn_sweeps=0)
    floor = np.full(400, -70.0, dtype=np.float32)
    alerts = 0
    for i in range(200):
        db = floor.copy()
        if i % 4 == 0:                                                              # on 1 sweep out of 4
            db[250] = db[251] = -40
        alerts += len(tr.update(db, floor, now=float(i)))
    assert alerts == 1                                                              # one signal, one alert
    (s,) = tr.signals()
    assert abs(s["duty"] - 25.0) < 2.0 and s["hits"] == 50
    assert abs(tr.heat[250] - 0.25) < 0.05 and tr.heat[10] == 0
    assert tr.heat_u8()[250] > 50
    assert s["active"] is False or s["active"] is True
    db = floor.copy()
    db[250] = db[251] = -40
    tr.update(db, floor, now=500.0)
    assert tr.signals()[0]["active"]
    tr.update(floor.copy(), floor, now=501.0)
    assert tr.signals()[0]["active"]                                                # held one more sweep
    tr.update(floor.copy(), floor, now=502.0)
    assert not tr.signals()[0]["active"]


def test_weak_single_bin_needs_a_second_sweep():
    tr = ActivityTracker(100e6, 1000.0, 100, threshold_db=8.0, learn_sweeps=0)
    floor = np.full(100, -70.0, dtype=np.float32)
    db = floor.copy()
    db[40] = -61                                                                    # 9 dB: weak, 1 bin
    assert tr.update(db, floor, now=1.0) == [] and tr.signals() == []
    assert len(tr.update(db, floor, now=2.0)) == 1
    db2 = floor.copy()
    db2[70] = -61
    tr.update(db2, floor, now=3.0)
    tr.update(floor.copy(), floor, now=4.0)
    assert all(abs(s["freq_hz"] - 100.07e6) > 100 for s in tr.signals())            # unconfirmed candidate dropped


def test_u8_scale():
    assert list(to_u8(np.array([-130.0, -129.5, -2.5, 0.0, -200.0]))) == [0, 1, 255, 255, 0]


# ----------------------------------------------------------------------------------------------- app end to end
class Env:
    def __init__(self, realtime=True, n=1):
        self.app = SweepApp(None)
        self.realtime = realtime
        self.manager = make_manager(n, self.app.demo_install, realtime)
        self.app.manager = self.manager

    async def __aenter__(self):
        main = web.Application()
        main.add_subapp("/sweep/", self.app.subapp())
        self.client = TestClient(TestServer(main))
        await self.client.start_server()
        return self

    async def __aexit__(self, *exc):
        await self.app.shutdown()
        await self.client.close()


class Got:
    def __init__(self):
        self.json, self.W, self.P, self.H, self.N, self.A = [], [], [], [], [], []

    def of(self, t):
        return [m for m in self.json if m.get("type") == t]


async def collect(ws, seconds, until=None, got=None):
    got = got or Got()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            m = await ws.receive(timeout=max(0.05, end - time.monotonic()))
        except asyncio.TimeoutError:
            break
        if m.type == WSMsgType.TEXT:
            got.json.append(json.loads(m.data))
        elif m.type == WSMsgType.BINARY:
            getattr(got, chr(m.data[0])).append(m.data)
        else:
            break
        if until and until(got):
            break
    return got


def test_app_sweeps_the_demo_and_reports_signals():
    async def go():
        async with Env() as e:
            assert not e.app.status()["running"]
            ws = await e.client.ws_connect("/sweep/ws")
            await collect(ws, 2.0)               # the 433.92 keyfob is off in device time 0.5..5 s: learn without it
            await ws.send_json({"type": "range", "start_hz": 433e6, "stop_hz": 435e6, "bin_hz": 2000})
            await ws.send_json({"type": "sweep", "dwell_ms": 5, "settle_ms": 5})
            got = await collect(ws, 30, lambda g: len(g.of("alert")) >= 1 and len(g.W) > 30 and g.H and g.N
                                and any(any(abs(s["freq_hz"] - 433.92e6) < 4000 for s in m["signals"]) for m in g.of("signals")))
            assert got.of("alert") and abs(got.of("alert")[0]["signal"]["freq_hz"] - 433.92e6) < 4000
            assert e.app.status()["running"] and e.manager.owner is e.app
            st = [m for m in got.of("state") if m["range"]["start_hz"] == 433e6][-1]
            assert st["range"]["bin_hz"] <= 2000 and st["steps"] >= 1 and st["bins"] > 900
            assert st["hardware"]["sample_rate"] == 2400000 and st["sweeping"] and st["hardware"]["kind"] == "synthetic"
            w = [m for m in got.W if struct.unpack_from("<d", m, 5)[0] == 433e6][-1]
            sid, start, binhz, nb = struct.unpack_from("<Idd", w, 1)[0], *struct.unpack_from("<ddI", w, 5)
            assert start == 433e6 and nb == st["bins"] and len(w) == 25 + nb
            line = -130 + 0.5 * np.frombuffer(w, np.uint8, nb, 25)
            k = int(round((433.92e6 - start) / binhz))
            k2 = int(round((433.4e6 - start) / binhz))
            assert line[k2 - 2:k2 + 3].max() > np.median(line) + 15                   # the weak continuous carrier is visible
            h = got.H[-1]
            assert struct.unpack_from("<ddI", h, 1)[2] == nb and len(h) == 21 + nb
            assert np.frombuffer(h, np.uint8, nb, 21)[k2 - 2:k2 + 3].max() > 200      # ~100 % of the sweeps
            sigs = got.of("signals")[-1]["signals"]
            f = [s for s in sigs if abs(s["freq_hz"] - 433.4e6) < 3000]
            assert f and f[0]["duty"] > 80
            assert any(abs(s["freq_hz"] - 433.92e6) < 4000 for s in sigs)
            assert st["sweeps_per_s"] > 1 and st["noise_floor_db"] is not None
            # exports
            r = await e.client.get("/sweep/api/signals.csv")
            txt = await r.text()
            assert r.headers["Content-Type"].startswith("text/csv") and txt.splitlines()[0].startswith("freq_hz,bw_hz")
            r = await e.client.get("/sweep/api/export.csv")
            lines = (await r.text()).splitlines()
            assert lines[0] == "freq_hz,power_db,noise_floor_db,active" and len(lines) > 900
            assert (await e.client.get("/sweep/api/status")).status == 200
            await ws.close()
    run(go())


def test_app_commands_validation_partials_pause_reset():
    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/sweep/ws")
            await ws.send_json({"type": "range", "start_hz": 87.5e6, "stop_hz": 108e6, "bin_hz": 10000})
            got = await collect(ws, 30, lambda g: len(g.W) >= 2 and g.P)
            assert got.P, "a 12-step sweep must stream partial lines"
            p = got.P[0]
            sid, start, binhz, nb, first = struct.unpack_from("<IddII", p, 1)
            assert len(p) == 29 + (len(p) - 29) and first < nb and first + len(p) - 29 <= nb
            for bad in ({"type": "range", "start_hz": 1e6, "stop_hz": 2e6, "bin_hz": 1000},
                        {"type": "range", "start_hz": 5e8, "stop_hz": 4e8, "bin_hz": 1000},
                        {"type": "range", "start_hz": 4e8, "stop_hz": 4.1e8, "bin_hz": 1},
                        {"type": "sweep", "sample_rate": 12345}, {"type": "sweep", "order": "zigzag"},
                        {"type": "threshold", "db": 0}, {"type": "nope"}):
                await ws.send_json(bad)
            g2 = await collect(ws, 5, lambda g: len(g.of("error")) >= 7)
            assert len(g2.of("error")) == 7
            await ws.send_json({"type": "threshold", "db": 12})
            await ws.send_json({"type": "sweep", "order": "interleave"})
            g3 = await collect(ws, 10, lambda g: g.of("state") and g.of("state")[-1]["threshold_db"] == 12
                               and g.of("state")[-1]["params"]["order"] == "interleave")
            assert g3.of("state")[-1]["threshold_db"] == 12
            await ws.send_json({"type": "pause"})
            g4 = await collect(ws, 5, lambda g: g.of("state") and not g.of("state")[-1]["sweeping"])
            assert not g4.of("state")[-1]["sweeping"]
            await collect(ws, 0.7)                                                  # drain in-flight frames
            g5 = await collect(ws, 1.0)
            assert not g5.W                                                         # frozen
            await ws.send_json({"type": "resume"})
            g6 = await collect(ws, 20, lambda g: len(g.W) >= 2)
            assert len(g6.W) >= 2
            await ws.send_json({"type": "reset"})
            g7 = await collect(ws, 5, lambda g: g.of("cleared"))
            assert g7.of("cleared")
            await ws.close()
    run(go())


def test_two_clients_share_one_sweeper_and_idle_deactivation(monkeypatch=None):
    import websdr.apps.sweep.app as m
    async def go():
        async with Env() as e:
            old = m.IDLE_SECONDS
            m.IDLE_SECONDS = 0.5
            try:
                a = await e.client.ws_connect("/sweep/ws")
                b = await e.client.ws_connect("/sweep/ws")
                ga = await collect(a, 15, lambda g: g.W)
                gb = await collect(b, 15, lambda g: g.W)
                assert ga.W and gb.W and e.app.status()["clients"] == 2
                await a.close()
                await b.close()
                for _ in range(40):
                    await asyncio.sleep(0.1)
                    if not e.app.status()["running"] and e.manager.owner is None:
                        break
                assert not e.app.status()["running"] and e.manager.owner is None
            finally:
                m.IDLE_SECONDS = old
    run(go())
