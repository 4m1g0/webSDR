"""RDS: block layer, group parsing, RF round trips (noise, carrier offset), full chain and the FM app message."""
import asyncio
import datetime as dt
import json
import time

import numpy as np
import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.fm.app import DEMO_RDS, FmApp
from websdr.apps.fm.dsp import Demodulator
from websdr.apps.fm.rds import (OFFSETS, PTY_EU, PTY_US, RdsDecoder, _CORRECTION, crc10, encode_block, rds_char,
                                syndrome)
from websdr.apps.fm.rds_synth import RdsStream, rds_baseband
from websdr.device import DeviceManager, SyntheticDevice

MPX_RATE = 2_400_000 / 9
CLOCK = dt.datetime(2026, 12, 20, 14, 30, tzinfo=dt.timezone(dt.timedelta(hours=1)))
RT = ["Now playing: Demo Song - Demo Artist", "Second message"]
KW = dict(pi=0xC201, ps="RADIO 1", rt=RT, pty=10, tp=True, ta=False, ms=True, af=[91.3, 94.0], clock=CLOCK, rt_period_s=600)


def run(coro, timeout=90):
    return asyncio.run(asyncio.wait_for(coro, timeout))


def rf(seconds, snr_db=None, carrier_hz=57000.0, seed=0, **kw):
    """RDS MPX (units of full deviation) plus white noise; SNR = RDS power / noise power in a 4.8 kHz band around 57 kHz."""
    n = int(seconds * MPX_RATE)
    x = rds_baseband(np.arange(n), MPX_RATE, **{**KW, **kw}, carrier_hz=carrier_hz)
    if snr_db is not None:
        nvar = float(np.mean(x.astype(np.float64) ** 2)) / 10 ** (snr_db / 10) * (MPX_RATE / 2) / 4800
        x = x + np.random.default_rng(seed).standard_normal(n).astype(np.float32) * np.float32(np.sqrt(nvar))
    return x


def decode(x, block=17777):
    d = RdsDecoder(MPX_RATE)
    for i in range(0, len(x), block):
        d.process(x[i:i + block])
    return d


def full(info):
    return (info["pi"] == "C201" and info["ps"] == "RADIO 1 " and info["rt"] == RT[0] and info["pty"] == 10
            and info["tp"] is True and info["clock"] == "2026-12-20T14:30+01:00")


# ---------------------------------------------------------------------------------------------- block layer

def test_crc_offsets_and_correction_table():
    assert OFFSETS == {"A": 0x0FC, "B": 0x198, "C": 0x168, "C'": 0x350, "D": 0x1B4}
    rng = np.random.default_rng(1)
    for data in rng.integers(0, 65536, 50).tolist():
        for name, off in OFFSETS.items():
            assert syndrome(encode_block(data, name)) == off
        assert crc10(data) == (encode_block(data, "A") & 0x3FF) ^ OFFSETS["A"]
    # every single-bit and 2-bit burst error has its own non-zero syndrome
    assert len(_CORRECTION) >= 26 + 24
    assert 0 not in _CORRECTION
    assert rds_char(0x41) == "A" and rds_char(0x0D) == "\r" and rds_char(0x8A) == "Ñ"
    assert len(PTY_EU) == len(PTY_US) == 32 and PTY_EU[10] == "Pop Music" and PTY_US[10] == "Country"


def stream_bits(n_groups, g0=0, **kw):
    s = RdsStream(**{**KW, **kw})
    return s, s.data_bits(g0 * 104, (g0 + n_groups) * 104)


def test_bit_level_roundtrip_all_fields():
    s, bits = stream_bits(600)                                       # ~52 s of data
    d = RdsDecoder(MPX_RATE)
    d.feed_bits(bits)
    i = d.info()
    assert full(i) and i["pty_name"] == "Pop Music" and i["af"] == [91.3, 94.0]
    assert i["ms"] == "music" and i["ta"] is False and i["pi_country"] == 12 and i["pi_ref"] == 1
    assert i["groups"] >= 590 and i["ber"] == 0.0 and i["locked"] is True


def test_radiotext_rotation_ab_flag_and_clock_advance():
    s, bits = stream_bits(800, rt_period_s=20)
    d = RdsDecoder(MPX_RATE)
    seen = []
    for g in range(800):
        d.feed_bits(bits[g * 104:(g + 1) * 104])
        rt = d.info()["rt"]
        if rt and (not seen or seen[-1] != rt):
            seen.append(rt)
    assert seen[:3] == [RT[0], RT[1], RT[0]]
    assert d.info()["clock"] == "2026-12-20T14:31+01:00"


def test_version_increments_only_on_published_change():
    s, bits = stream_bits(400)
    d = RdsDecoder(MPX_RATE)
    d.feed_bits(bits[: 104 * 100])
    v = d.info()["version"]
    assert v > 0
    d.feed_bits(bits[104 * 100: 104 * 101])        # one more group of the same data
    assert d.info()["version"] == v
    d.feed_bits(bits[104 * 101:])
    assert d.info()["version"] >= v and d.info()["clock"]


def test_ps_not_published_until_all_segments_seen_and_confirmed():
    s, bits = stream_bits(40)
    d = RdsDecoder(MPX_RATE)
    d.feed_bits(bits[: 104 * 6])                    # PS needs 4 segments, each twice
    assert d.info()["ps"] is None
    d.feed_bits(bits[104 * 6:])
    assert d.info()["ps"] == "RADIO 1 "


def test_bit_slip_resync_and_new_station():
    a_s, a = stream_bits(200)
    b_s, b = stream_bits(300, pi=0xE311, ps="ONDA 100", rt=["Other text"], pty=1)
    d = RdsDecoder(MPX_RATE)
    d.feed_bits(a)
    assert d.info()["pi"] == "C201" and d.info()["locked"]
    d.feed_bits(b[1:])                              # one bit lost: every block is shifted
    i = d.info()
    assert i["pi"] == "E311" and i["ps"] == "ONDA 100" and i["rt"] == "Other text" and i["pty"] == 1
    assert i["locked"]
    # an inserted bit, in the middle of a stream of one station
    s, bits = stream_bits(300)
    cut = 104 * 150 + 17
    d = RdsDecoder(MPX_RATE)
    d.feed_bits(np.concatenate((bits[:cut], [1], bits[cut:])))
    i = d.info()
    assert i["locked"] and i["ps"] == "RADIO 1 " and i["groups"] > 280


def test_error_correction_and_rejection():
    s, bits = stream_bits(500)
    rng = np.random.default_rng(3)
    # one flipped bit in every block of ~1/3 of the groups: all corrected, nothing lost
    noisy = bits.copy()
    for g in range(500):
        if g % 3 == 0:
            for blk in range(4):
                noisy[g * 104 + blk * 26 + int(rng.integers(0, 26))] ^= 1
    d = RdsDecoder(MPX_RATE)
    d.feed_bits(noisy)
    i = d.info()
    assert i["groups"] >= 495 and full(i) and i["ber"] == 0.0
    # a 6-bit burst inside a block cannot be corrected: the block is rejected, never turned into other data
    noisy = bits.copy()
    for g in range(10, 490, 5):
        noisy[g * 104 + 30: g * 104 + 36] ^= 1
    d = RdsDecoder(MPX_RATE)
    d.feed_bits(noisy)
    i = d.info()
    assert 390 <= i["groups"] <= 410 and full(i) and i["ber"] > 0


def test_random_bit_errors_never_corrupt_text():
    s, bits = stream_bits(600)
    rng = np.random.default_rng(5)
    noisy = bits ^ (rng.random(len(bits)) < 0.01).astype(np.uint8)       # BER 1e-2
    d = RdsDecoder(MPX_RATE)
    d.feed_bits(noisy)
    i = d.info()
    assert full(i) and i["groups"] > 350


# ---------------------------------------------------------------------------------------------- RF layer

def test_rf_roundtrip_clean_and_chunking():
    x = rf(8)
    for blk in (4096, 17777, 90001):
        assert full(decode(x, blk).info())
    # chunked rendering of the synth equals one-shot rendering
    n = len(x)
    parts = np.concatenate([rds_baseband(np.arange(i, min(i + 7777, n)), MPX_RATE, **KW) for i in range(0, n, 7777)])
    assert np.allclose(parts, x, atol=1e-6)


@pytest.mark.parametrize("off", [-300.0, -120.0, 0.0, 75.0, 300.0])
def test_rf_carrier_offset(off):
    i = decode(rf(9, carrier_hz=57000.0 + off)).info()
    assert full(i)
    assert abs(i["carrier_offset_hz"] - off) < 6


@pytest.mark.parametrize("snr", [12, 6])
def test_rf_noise(snr):
    """RDS power / noise power in a 4.8 kHz band around 57 kHz (measured limit is about 0 dB; margin kept for CI)."""
    ok = 0
    for seed in range(2):
        i = decode(rf(16, snr_db=snr, seed=seed)).info()
        ok += full(i)
    assert ok == 2


def test_rf_recovers_from_wrong_half_bit_timing():
    d = RdsDecoder(MPX_RATE)
    d._psi += np.pi                                  # worst case: the bit clock line is first read half a bit off
    x = rf(30)
    for i in range(0, len(x), 17777):
        d.process(x[i:i + 17777])
    assert full(d.info())


def test_rf_pure_noise_and_unmodulated_never_lock():
    rng = np.random.default_rng(9)
    d = decode(rng.standard_normal(int(6 * MPX_RATE)).astype(np.float32) * 0.05)
    i = d.info()
    assert i["pi"] is None and i["ps"] is None and i["rt"] is None and i["groups"] == 0
    # strong audio-band content without a subcarrier
    t = np.arange(int(6 * MPX_RATE)) / MPX_RATE
    x = (0.4 * np.sin(2 * np.pi * 1000 * t) + 0.1 * np.sin(2 * np.pi * 19000 * t)).astype(np.float32)
    assert decode(x).info()["pi"] is None


def test_decoder_reset_and_rate_check():
    d = decode(rf(7))
    assert full(d.info())
    d.reset()
    i = d.info()
    assert i["pi"] is None and i["ps"] is None and i["rt"] is None and i["version"] == 0 and not i["locked"]
    assert full(decode(rf(7)).info())
    with pytest.raises(ValueError):
        RdsDecoder(48000)


# ---------------------------------------------------------------------------------------------- chain / app

def demo_device(**kw):
    dev = SyntheticDevice(realtime=False, **kw)
    FmApp.demo_install(FmApp.__new__(FmApp), dev)
    return dev


def test_full_chain_synthetic_device_to_demodulator():
    fs, f = 2_400_000, 94.0e6
    dev = demo_device()
    center = f - 0.25 * fs
    dev.open(center, fs)
    d = Demodulator(fs, "wfm", f - center)
    for k in range(10 * 15):
        d.process(dev.read(fs // 15))
    i = d.rds.info()
    assert i["ps"] == "KISS FM " and i["pi"] == "E4A7" and i["rt"].startswith("Now playing: Test Track")
    assert i["pty_name"] == "Rock Music" and i["locked"] and i["clock"]
    # same station, audio off path (RDS-only) and a station without RDS
    dev.open(center, fs)
    d2 = Demodulator(fs, "wfm", f - center)
    for k in range(10 * 15):
        d2.process_rds(dev.read(fs // 15))
    assert d2.rds.info()["ps"] == "KISS FM "
    d3 = Demodulator(fs, "wfm", 97.7e6 - center)
    dev.open(center, fs)
    for k in range(8 * 15):
        d3.process(dev.read(fs // 15))
    assert d3.rds.info()["pi"] is None and not d3.rds.locked
    # not decoded outside WFM
    d4 = Demodulator(fs, "nfm", f - center)
    assert d4.rds is None
    assert d4.process(dev.read(fs // 15)).ndim == 1


def test_demo_stations_all_decode_and_cpu_budget():
    fs = 2_400_000
    got, cpu, secs = {}, 0.0, 10
    for f, st in DEMO_RDS.items():
        dev = demo_device()
        center = f - 0.25 * fs
        dev.open(center, fs)
        d = Demodulator(fs, "wfm", f - center)
        for k in range(secs * 15):
            iq = dev.read(fs // 15)
            t = time.process_time()
            d.process_rds(iq)
            cpu += time.process_time() - t
        got[f] = d.rds.info()
        assert got[f]["ps"] == st["ps"].ljust(8)[:8] and got[f]["pi"] == f"{st['pi']:04X}"
    print("RDS-only path cpu per client: %.1f %% of one core (channel filter + discriminator + RDS)"
          % (100 * cpu / (secs * len(DEMO_RDS))))


def test_rds_cpu_cost_of_decoder_alone():
    x = rf(10, snr_db=15)
    d = RdsDecoder(MPX_RATE)
    t = time.process_time()
    for i in range(0, len(x), 17777):
        d.process(x[i:i + 17777])
    cost = (time.process_time() - t) / 10
    print("RdsDecoder alone: %.2f %% of a core" % (100 * cost))
    assert cost < 0.05


class Env:
    def __init__(self):
        self.manager = DeviceManager(lambda: demo_device_rt())
        self.fm = FmApp(self.manager)

    async def __aenter__(self):
        main = web.Application()
        main.add_subapp("/fm/", self.fm.subapp())
        self.client = TestClient(TestServer(main))
        await self.client.start_server()
        return self

    async def __aexit__(self, *exc):
        await self.client.close()
        await self.fm.shutdown()


def demo_device_rt():
    dev = SyntheticDevice(realtime=True)
    FmApp.demo_install(FmApp.__new__(FmApp), dev)
    return dev


async def messages(ws, seconds, until=None):
    out = []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            m = await ws.receive(timeout=max(0.01, end - time.monotonic()))
        except asyncio.TimeoutError:
            break
        if m.type == WSMsgType.TEXT:
            out.append(json.loads(m.data))
            if until and until(out):
                break
        elif m.type != WSMsgType.BINARY:
            break
    return out


def test_app_sends_rds_messages_resets_and_signal_flag():
    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/fm/ws")
            await ws.send_json({"type": "tune", "freq_hz": 100.1e6})
            msgs = await messages(ws, 25, lambda o: any(m.get("type") == "rds" and m.get("ps") for m in o)
                                  and any(m.get("type") == "state" and m["signal"].get("rds") for m in o))
            rds = [m for m in msgs if m["type"] == "rds" and not m.get("reset")]
            assert rds, "no rds message (audio is off: the RDS-only path must run)"
            last = rds[-1]
            assert last["ps"] == "ONDA 100" and last["pi"] == "E311" and last["freq_hz"] == 100.1e6
            assert last["version"] > 0 and "reset" not in last and last["pty_name"] == "News"
            assert any(m["type"] == "state" and m["signal"].get("rds") is True for m in msgs)
            # retune: reset message, no stale data afterwards
            await ws.send_json({"type": "tune", "freq_hz": 99.3e6})
            msgs = await messages(ws, 2.5)
            resets = [i for i, m in enumerate(msgs) if m.get("type") == "rds" and m.get("reset")]
            assert resets
            assert not any(m["type"] == "rds" and m.get("ps") for m in msgs)
            # mode change also resets
            await ws.send_json({"type": "mode", "mode": "nfm"})
            msgs = await messages(ws, 1.5, lambda o: any(m.get("reset") for m in o))
            assert any(m.get("type") == "rds" and m.get("reset") for m in msgs)
            await ws.close()
    run(go())
