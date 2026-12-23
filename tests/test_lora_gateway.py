"""All the channels of a plan at once: channelizer, search below the noise, simultaneous frames, ghosts, and the app."""
import asyncio
import json
import time

import numpy as np
import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.lora import synth
from websdr.apps.lora.app import SAMPLE_RATES, LoraApp
from websdr.apps.lora.gateway import Channelizer, Gateway, groups, tuning
from websdr.device import DeviceManager, TuningRefused
from websdr.server import create_shell

F = groups()[0]["channels"]
C, FS = tuning(F, 125000, SAMPLE_RATES)


def noise(n, seed, power=1.0):
    r = np.random.default_rng(seed)
    return ((r.standard_normal(n, np.float32) + 1j * r.standard_normal(n, np.float32)) * np.float32((power / 2) ** 0.5)).astype(np.complex64)


def capture(frames, seconds, seed=1):
    """``frames``: (start s, channel, SF, payload, SNR in 125 kHz, inverted); noise of power 1 in 125 kHz."""
    x = noise(int(seconds * FS), seed, FS / 125000)
    for t0, f, sf, pl, snr, inv in frames:
        s = synth.modulate(pl, sf, 125000, FS, cfo=1500.0, fc=f) * np.float32(10 ** (snr / 20))
        s = np.conj(s) if inv else s
        a = int(t0 * FS)
        x[a:a + len(s)] += s * np.exp(2j * np.pi * (f - C) * np.arange(len(s)) / FS).astype(np.complex64)
    return x


def feed(g, x, step=FS // 20):
    return [e for i in range(0, len(x), step) for e in g.process(x[i:i + step])]


def got(evs):
    return sorted((e["freq_hz"], e["sf"], e["decoded"]["payload_hex"]) for e in evs if (e["decoded"] or {}).get("crc_ok"))


@pytest.mark.parametrize("fs", SAMPLE_RATES)
def test_channelizer_frequency_rejection_and_continuity(fs):
    offs = [-300e3, 100e3, 300e3]
    x = np.exp(2j * np.pi * (100e3 + 20e3) * np.arange(fs // 4) / fs).astype(np.complex64)
    a = Channelizer(fs, offs, 125000)
    y = a.process(x)
    assert a.fs_out == 250000 and np.abs(a.residual).max() < 26
    b = Channelizer(fs, offs, 125000)
    z = np.concatenate([b.process(x[i:i + 7001]) for i in range(0, len(x), 7001)], axis=1)
    np.testing.assert_allclose(y, z, atol=1e-5)
    p = y[1, 500:]
    step = np.angle(p[1:] * np.conj(p[:-1])) * 250000 / 2 / np.pi
    assert np.abs(step - 20e3 - a.residual[1]).max() < 20 and np.abs(np.abs(p) - 1).max() < 0.02          # no jump between blocks
    assert np.abs(y[[0, 2], 500:]).max() < 1e-3


def test_plans_and_tuning():
    assert F == [867100000 + 200000 * i for i in range(8)] and (C, FS) == (867.8e6, 1920000)
    for g in groups():
        c, r = tuning(g["channels"], 125000, SAMPLE_RATES)
        assert all(abs(f - c) + 62500 <= 0.451 * r for f in g["channels"])
    with pytest.raises(ValueError, match="takes in"):
        tuning([867.1e6, 869.525e6], 125000, SAMPLE_RATES)


@pytest.mark.parametrize("sf, snr", [(7, -5), (8, -8), (9, -10), (10, -13), (11, -16), (12, -18)])
def test_frames_below_the_noise_in_any_channel(sf, snr):
    fr = [(0.1, F[(sf * 3) % 8], sf, b"weak node", snr, False)]
    ev = feed(Gateway(FS, C, F), capture(fr, 0.4 + 60 * (1 << sf) / 125000, sf))
    assert got(ev) == [(fr[0][1], sf, b"weak node".hex())]
    e = ev[0]
    assert abs(e["cfo_hz"] - 1500) < max(60, 0.2 * 125000 / (1 << sf)) and abs(e["snr_db"] - snr) < 4 and e["_iq"][0] <= e["start_sample"]


def test_simultaneous_frames_in_channels_and_spreading_factors():
    fr = [(0.1 + 0.01 * i, F[i], 7 + i % 4, b"channel %d" % i, 8, False) for i in range(8)]
    fr += [(0.12, F[0], 10, b"same channel, slower", 8, False), (0.45, F[0], 7, b"and again", 8, False)]
    ev = feed(Gateway(FS, C, F), capture(fr, 1.2))
    assert got(ev) == sorted((f, sf, pl.hex()) for _t, f, sf, pl, _s, _i in fr)


def test_strong_frames_leave_no_ghosts():
    fr = [(0.1, F[2], 7, b"very close " * 4, 45, False), (0.5, F[5], 9, b"very close too", 45, False)]
    ev = feed(Gateway(FS, C, F, direction="both"), capture(fr, 1.2))
    assert len(ev) == 2 and len(got(ev)) == 2


def test_direction():
    fr = [(0.1, F[1], 8, b"up", 5, False), (0.3, F[1], 8, b"down", 5, True)]
    x = capture(fr, 0.7)
    for d, want in (("up", {b"up": False}), ("down", {b"down": True}), ("both", {b"up": False, b"down": True})):
        ev = feed(Gateway(FS, C, F, direction=d), x)
        assert {bytes.fromhex(e["decoded"]["payload_hex"]): e["iq_inverted"] for e in ev} == want


def test_noise_alone_gives_nothing_and_chunks_do_not_matter():
    g = Gateway(FS, C, F, direction="both")
    assert [e for s in range(6) for e in feed(g, noise(FS, s))] == []
    x = capture([(0.1, F[3], 9, b"chunks", 0, False)], 0.6)
    a, b = feed(Gateway(FS, C, F, t0=0), x), feed(Gateway(FS, C, F, t0=0), x, 33333)
    assert got(a) == got(b) and a[0]["start_sample"] == b[0]["start_sample"]


# ---------------------------------------------------------------- the app
def test_app_receives_every_channel_and_goes_back_to_one():
    async def go():
        apps = []
        m = DeviceManager.demo(1, lambda d: [a.demo_install(d) for a in apps])
        app = LoraApp(m)
        apps.append(app)
        c = TestClient(TestServer(create_shell([app], m, instances=0)))
        await c.start_server()
        ws = await c.ws_connect("/lora/ws")
        seen, states, errors, kinds = [], [], [], set()

        async def until(pred, t):
            end = time.monotonic() + t
            while not pred() and time.monotonic() < end:
                try:
                    msg = await ws.receive(timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                if msg.type != WSMsgType.TEXT:
                    kinds.add(chr(msg.data[0]))
                    continue
                v = json.loads(msg.data)
                {"packet": seen, "state": states, "error": errors}.get(v["type"], []).append(v)
        await until(lambda: states and states[-1]["hardware"]["kind"] == "synthetic", 5)
        await ws.send_json({"type": "multi", "plan": "nope"})
        await until(lambda: errors, 5)
        assert "unknown channel plan" in errors[0]["message"] and app.multi is None
        await ws.send_json({"type": "multi", "plan": "EU868"})
        t0 = time.monotonic()
        want = {(868.1e6, 7), (868.3e6, 9), (867.5e6, 7), (867.7e6, 10)}                   # the last one is below the noise
        ok = lambda: {(p["freq_hz"], p["sf"]) for p in seen if (p["decoded"] or {}).get("crc_ok")}      # noqa: E731
        await until(lambda: want <= ok(), 20)
        assert want <= ok(), (ok(), time.monotonic() - t0)
        assert all(p["snr_db"] < 0 for p in seen if p["freq_hz"] == 867.7e6)
        st = states[-1]
        assert st["hardware"]["sample_rate"] == 1920000 and len(st["multi"]["channels"]) == 8 and {"C", "D", "S"} <= kinds
        assert len({s["channel"]["freq_hz"] for s in states}) > 1                          # the views followed the activity
        p = seen[-1]
        assert (await (await c.get(f"/lora/api/packets/{p['id']}/chirps")).json())["n_syms"] == len(p["symbols"])
        await ws.send_json({"type": "focus", "freq_hz": 867.72e6})
        await until(lambda: states[-1]["channel"]["freq_hz"] == 867.7e6, 3)
        assert states[-1]["channel"]["freq_hz"] == 867.7e6 and not states[-1]["multi"]["follow"]
        for i in range(6):                                                                # switching while it receives must not stop the reader
            await ws.send_json({"type": "channel", "freq_hz": 868.3e6 if i % 2 else 865e6} if i % 2 else {"type": "multi", "plan": "EU868-RX2"})
        await until(lambda: states[-1]["multi"] is None and states[-1]["channel"]["freq_hz"] == 868.3e6, 5)
        n = len(seen)
        await until(lambda: len(seen) > n + 1, 12)
        assert len(seen) > n and seen[-1]["freq_hz"] == 868.3e6 and app.error is None and app.status()["running"]
        await c.close()
    asyncio.run(asyncio.wait_for(go(), 80))


def test_a_refused_retune_keeps_the_single_channel():
    async def go():
        a = LoraApp(None)

        async def no(_msg):
            raise TuningRefused("shared")
        a._hardware = no
        with pytest.raises(TuningRefused):
            await a._set_multi({"plan": "EU868"})
        assert a.multi is None and a.ch["freq_hz"] == 868.1e6 and a._det is not None
        with pytest.raises(ValueError, match="one channel"):
            a._focus({"freq_hz": 1})
    asyncio.run(go())
