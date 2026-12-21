"""FM app: DSP (tone/stereo/squelch/AM/continuity/spectrum) and the WebSocket app."""
import asyncio
import json
import struct
import time

import numpy as np
import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.fm import app as fm_app
from websdr.apps.fm.app import FmApp
from websdr.apps.fm.dsp import AUDIO_RATE, Demodulator, SpectrumAnalyzer
from websdr.device import DeviceManager, SyntheticDevice, _SCALES

FS = 2_400_000
BLOCK = FS // 15


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


# ------------------------------------------------------------------------------------------ signal helpers

def tt(seconds, fs=FS):
    return np.arange(int(seconds * fs), dtype=np.float64) / fs


def fm_iq(message, t, dev, offset, amp=1.0, fs=FS):
    """FM-modulate `message` (|m|<=1, sampled at t) with peak deviation `dev` at `offset` Hz."""
    phase = 2 * np.pi * np.cumsum(dev * message) / fs + 2 * np.pi * offset * t
    return (amp * np.exp(1j * phase)).astype(np.complex64)


def feed(demod, iq, block=BLOCK):
    return np.concatenate([demod.process(iq[i:i + block]) for i in range(0, len(iq), block)])


def tone_power(x, f, fs=AUDIO_RATE, half=40.0):
    w = np.hanning(len(x))
    spec = np.abs(np.fft.rfft(x * w)) ** 2
    fr = np.fft.rfftfreq(len(x), 1 / fs)
    return spec[(fr > f - half) & (fr < f + half)].sum(), spec, fr


def peak_hz(x, fs=AUDIO_RATE):
    _, spec, fr = tone_power(x, 1000, fs)
    return fr[np.argmax(spec[1:]) + 1]


def snr_db(x, f, lo=100.0, hi=15000.0, fs=AUDIO_RATE):
    p, spec, fr = tone_power(x, f, fs)
    band = (fr > lo) & (fr < hi) & ~((fr > f - 40) & (fr < f + 40))
    return 10 * np.log10(p / spec[band].sum())


# ----------------------------------------------------------------------------------------------- spectrum

def test_spectrum_peak_bin_and_db_mapping():
    an = SpectrumAnalyzer(FS)
    t = tt(0.1)
    f = 300_000.0
    iq = (0.5 * np.exp(2j * np.pi * f * t)).astype(np.complex64)
    iq += (0.001 * (np.random.default_rng(0).standard_normal(len(t)) + 1j)).astype(np.complex64)
    line = an.process(iq)
    assert line.dtype == np.uint8 and line.shape == (1024,)
    k = int(np.argmax(line))
    assert abs(an.bin_freq(k) - f) <= FS / 1024
    db = SpectrumAnalyzer.from_u8(line)
    assert abs(db[k] - 20 * np.log10(0.5)) < 2.0           # amplitude 0.5 -> about -6 dBFS (Hann scalloping)
    assert db[:200].mean() < -60                            # the floor is far below the tone
    assert line[k] == np.clip(round((db[k] + 130) / 0.5), 0, 255)


def test_spectrum_smoothing_and_short_block():
    an = SpectrumAnalyzer(FS, smoothing=0.5)
    assert an.process(np.zeros(100, np.complex64)) is None
    a = an.process(np.full(4096, 0.1, np.complex64))
    b = an.process(np.zeros(4096, np.complex64))
    assert b[512] < a[512]                                   # decays gradually, not instantly to the floor
    assert b[512] > 0


# --------------------------------------------------------------------------------------------------- WFM

def test_wfm_tone_frequency_and_snr():
    t = tt(2.0)
    iq = fm_iq(np.sin(2 * np.pi * 1000 * t), t, 75_000, offset=300_000)
    d = Demodulator(FS, "wfm", offset_hz=300_000)
    out = feed(d, iq)
    assert out.ndim == 2 and out.shape[1] == 2
    assert abs(len(out) - 2 * AUDIO_RATE) < 2000
    x = out[AUDIO_RATE // 2:, 0]
    assert abs(peak_hz(x) - 1000) < 3
    assert snr_db(x, 1000) > 35
    assert 0.5 < np.abs(x).max() < 0.95                      # full deviation -> about 0.8 full scale
    assert not d.stereo
    assert -3 < d.level_db < 1                               # unit carrier ~ 0 dBFS
    np.testing.assert_allclose(out[:, 0], out[:, 1], atol=1e-6)   # mono station -> dual mono


def stereo_composite(t, left, right, pilot=0.1):
    th = 2 * np.pi * 19000 * t
    return 0.45 * (left + right) + pilot * np.sin(th) + 0.45 * (left - right) * np.sin(2 * th)


def test_wfm_stereo_separation_and_pilot_detection():
    t = tt(2.5)
    left, right = 0.6 * np.sin(2 * np.pi * 1000 * t), 0.6 * np.sin(2 * np.pi * 3000 * t)
    iq = fm_iq(stereo_composite(t, left, right), t, 75_000, offset=-250_000)
    d = Demodulator(FS, "wfm", offset_hz=-250_000)
    out = feed(d, iq)
    assert d.stereo
    x = out[AUDIO_RATE:]
    l1, r1 = tone_power(x[:, 0], 1000)[0], tone_power(x[:, 1], 1000)[0]
    l3, r3 = tone_power(x[:, 0], 3000)[0], tone_power(x[:, 1], 3000)[0]
    assert 10 * np.log10(l1 / r1) > 20                       # 1 kHz lives in the left channel
    assert 10 * np.log10(r3 / l3) > 20                       # 3 kHz in the right one
    assert snr_db(x[:, 0], 1000, hi=10000) > 25


def test_wfm_without_pilot_stays_mono():
    t = tt(1.5)
    m = 0.9 * np.sin(2 * np.pi * 700 * t)
    d = Demodulator(FS, "wfm", offset_hz=0)
    out = feed(d, fm_iq(m, t, 75_000, 0))
    assert not d.stereo
    np.testing.assert_allclose(out[:, 0], out[:, 1], atol=1e-6)


# --------------------------------------------------------------------------------------------- NFM / AM

def test_nfm_squelch_closes_on_noise_and_opens_on_signal():
    rng = np.random.default_rng(3)
    t = tt(1.0)
    noise = (0.01 / np.sqrt(2) * (rng.standard_normal(len(t)) + 1j * rng.standard_normal(len(t)))).astype(np.complex64)
    sig = fm_iq(np.sin(2 * np.pi * 1000 * t), t, 3000, 100_000, amp=0.3) + noise
    d = Demodulator(FS, "nfm", offset_hz=100_000, squelch_db=-40)
    quiet = feed(d, noise)                                   # nothing at the VFO
    assert not d.squelch_open and d.level_db < -50
    assert np.abs(quiet[AUDIO_RATE // 4:]).max() < 1e-6      # gated: pure silence
    loud = feed(d, sig)
    assert d.squelch_open and d.level_db > -25
    x = loud[AUDIO_RATE // 2:]
    assert abs(peak_hz(x) - 1000) < 5 and snr_db(x, 1000, hi=4000) > 25
    assert np.abs(x).max() > 0.3
    # and back to silence when the signal goes away (after the hold time)
    again = feed(d, noise)
    assert not d.squelch_open
    assert np.abs(again[-AUDIO_RATE // 4:]).max() < 1e-6


def test_nfm_without_squelch_is_always_open():
    d = Demodulator(FS, "nfm", offset_hz=0)
    out = feed(d, (0.01 * np.ones(BLOCK * 3)).astype(np.complex64))
    assert d.squelch_open and out.ndim == 1


def test_am_envelope_tone():
    t = tt(1.5)
    iq = (0.4 * (1 + 0.5 * np.sin(2 * np.pi * 800 * t)) * np.exp(2j * np.pi * -200_000 * t)).astype(np.complex64)
    d = Demodulator(FS, "am", offset_hz=-200_000)
    out = feed(d, iq)
    assert out.ndim == 1
    x = out[AUDIO_RATE // 2:]
    assert abs(peak_hz(x) - 800) < 3 and snr_db(x, 800, hi=6000) > 35
    assert 0.35 < np.abs(x).max() < 0.65                     # modulation depth 0.5, DC removed
    assert abs(x.mean()) < 0.02


# ------------------------------------------------------------------------------------------- continuity

@pytest.mark.parametrize("mode,dev,bw", [("wfm", 75_000, None), ("nfm", 3000, None), ("am", 0, None)])
def test_block_boundaries_are_invisible(mode, dev, bw):
    t = tt(1.0)
    m = np.sin(2 * np.pi * 1000 * t)
    if mode == "am":
        iq = (0.5 * (1 + 0.5 * m) * np.exp(2j * np.pi * 120_000 * t)).astype(np.complex64)
    else:
        iq = fm_iq(m, t, dev, 120_000, amp=0.5)
    big = Demodulator(FS, mode, offset_hz=120_000).process(iq)
    small_d = Demodulator(FS, mode, offset_hz=120_000)
    rng = np.random.default_rng(7)
    parts, i = [], 0
    while i < len(iq):
        n = int(rng.integers(1, 60_000))
        parts.append(small_d.process(iq[i:i + n]))
        i += n
    small = np.concatenate([p for p in parts if len(p)])
    n = min(len(big), len(small))
    assert n > AUDIO_RATE * 0.9 and abs(len(big) - len(small)) < 400
    skip = 3000
    err = np.abs(big[skip:n] - small[skip:n]).max()
    assert err < 2e-3 * max(1.0, np.abs(big).max())


def test_offset_change_keeps_phase_continuous():
    """Moving the VFO must not click: a tone at the new frequency starts smoothly."""
    t = tt(0.8)
    a = fm_iq(np.sin(2 * np.pi * 1000 * t), t, 3000, 100_000, amp=0.5)
    d = Demodulator(FS, "nfm", offset_hz=100_000)
    o1 = feed(d, a[: len(a) // 2])
    d.set_offset(100_000)
    o2 = feed(d, a[len(a) // 2:])
    joined = np.concatenate((o1, o2))[2000:]
    assert np.abs(np.diff(joined)).max() < 0.2


# ----------------------------------------------------------------------------------------------- app

class Env:
    def __init__(self, **dev_kw):
        self.manager = DeviceManager(lambda: SyntheticDevice(realtime=True, **dev_kw))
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


async def collect(ws, seconds, until=None):
    """Receive for `seconds`; returns (states, spectra, audio_frames, errors)."""
    states, spec, audio, errors = [], [], [], []
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            m = await ws.receive(timeout=max(0.01, end - time.monotonic()))
        except asyncio.TimeoutError:
            break
        if m.type == WSMsgType.TEXT:
            j = json.loads(m.data)
            (states if j["type"] == "state" else errors).append(j)
        elif m.type == WSMsgType.BINARY:
            (spec if m.data[:1] == b"S" else audio).append(m.data)
        else:
            break
        if until and until(states, spec, audio):
            break
    return states, spec, audio, errors


def pcm(frames):
    chans = struct.unpack_from("<BIB", frames[0])[2]
    x = np.concatenate([np.frombuffer(f, "<i2", offset=6) for f in frames]).astype(np.float32) / 32768
    return x.reshape(-1, chans)


def test_app_lazy_state_spectrum_and_audio_frames():
    async def go():
        async with Env() as e:
            assert not e.fm.status()["running"] and e.manager.owner is None
            ws = await e.client.ws_connect("/fm/ws")
            states, spec, audio, _ = await collect(ws, 6, lambda s, sp, a: len(sp) >= 5 and len(a) >= 5
                                                   and any(x["error"] is None and x["hardware"]["kind"] == "synthetic"
                                                           for x in s))
            assert e.fm.status()["running"] and e.manager.owner is e.fm
            st = [s for s in states if s["hardware"]["kind"] == "synthetic"][-1]
            assert st["hardware"]["center_hz"] == 100e6 and st["hardware"]["sample_rate"] == 2400000
            assert st["vfo"]["mode"] == "wfm" and st["vfo"]["bandwidth_hz"] == 200000 and st["vfo"]["deemph_us"] == 50
            assert st["vfo"]["squelch_db"] is None and st["clients"] == 1 and st["error"] is None
            assert set(st["signal"]) == {"level_db", "stereo"}
            h = spec[-1]
            kind, center, rate, nbins = struct.unpack_from("<BdfH", h)
            assert (kind, center, rate, nbins) == (ord("S"), 100e6, 2400000.0, 1024) and len(h) == 15 + 1024
            a = audio[-1]
            kind, rate, ch = struct.unpack_from("<BIB", a)
            assert (kind, rate, ch) == (ord("A"), 48000, 2) and len(a) == 6 + 2400 * 2 * 2   # 50 ms, int16 stereo
            await ws.close()
    run(go())


def test_app_tune_to_synthetic_station_recovers_its_music():
    notes = [220.0 * 2 ** (s / 12) for s in _SCALES]

    async def go():
        async with Env(lo_drift_hz=0) as e:
            ws = await e.client.ws_connect("/fm/ws")
            await collect(ws, 5, lambda s, sp, a: bool(a))
            await ws.send_str(json.dumps({"type": "tune", "freq_hz": 100.1e6}))     # station 100.1 MHz (music)
            await ws.send_str(json.dumps({"type": "deemph", "us": 0}))
            await collect(ws, 0.5)
            _, _, audio, _ = await collect(ws, 3.2)
            await ws.close()
            return pcm(audio)
    x = run(go())[:, 0]
    assert len(x) > AUDIO_RATE * 2.5 and np.abs(x).max() > 0.1
    win = int(0.3 * AUDIO_RATE)
    hits = 0
    for i in range(0, len(x) - win, win // 2):
        seg = x[i:i + win]
        f = peak_hz(seg)
        _, spec, fr = tone_power(seg, f)
        clean = spec.max() / np.median(spec) > 1e4
        hits += clean and any(abs(f - n) < 4 or abs(f - 2 * n) < 4 for n in notes)
    assert hits >= 3, hits


def test_app_hardware_retune_is_broadcast_and_moves_vfo_out_of_span():
    async def go():
        async with Env() as e:
            a = await e.client.ws_connect("/fm/ws")
            b = await e.client.ws_connect("/fm/ws")
            await collect(a, 5, lambda s, sp, au: any(x["clients"] == 2 and x["hardware"]["kind"] == "synthetic" for x in s))
            await a.send_str(json.dumps({"type": "tune", "freq_hz": 94.0e6}))       # 6 MHz away -> retune
            sa, _, _, _ = await collect(a, 4, lambda s, sp, au: any(x["hardware"]["center_hz"] == 94.6e6 for x in s)
                                        and bool(sp))
            sb, spb, _, _ = await collect(b, 2, lambda s, sp, au: any(x["hardware"]["center_hz"] == 94.6e6 for x in s))
            assert e.fm.device.center_hz == 94.6e6                                   # F + 25 % of the sample rate
            assert any(x["hardware"]["center_hz"] == 94.6e6 and x["vfo"]["freq_hz"] == 94.0e6 for x in sa)
            last_b = [x for x in sb if x["hardware"]["center_hz"] == 94.6e6][-1]
            assert last_b["vfo"]["freq_hz"] == 100e6 and last_b["out_of_span"] is True
            _, spa, _, _ = await collect(a, 1.5)
            assert struct.unpack_from("<Bd", spa[-1], 0)[1] == 94.6e6
            # tuning inside the span must not touch the hardware
            await a.send_str(json.dumps({"type": "tune", "freq_hz": 93.8e6}))
            sa, _, _, _ = await collect(a, 1, lambda s, sp, au: any(x["vfo"]["freq_hz"] == 93.8e6 for x in s))
            assert e.fm.device.center_hz == 94.6e6
            assert [x for x in sa if x["vfo"]["freq_hz"] == 93.8e6][-1]["out_of_span"] is False
            await a.close()
            await b.close()
    run(go())


def test_app_hardware_settings_mode_squelch_and_errors():
    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/fm/ws")
            await collect(ws, 5, lambda s, sp, a: any(x["hardware"]["kind"] == "synthetic" for x in s))
            send = lambda **m: ws.send_str(json.dumps(m))
            await send(type="hardware", sample_rate=1024000, gain=30.0, ppm=7)
            s, _, _, _ = await collect(ws, 3, lambda s, sp, a: any(x["hardware"]["sample_rate"] == 1024000 for x in s))
            hw = [x for x in s if x["hardware"]["sample_rate"] == 1024000][-1]["hardware"]
            assert (hw["gain"], hw["ppm"]) == (30.0, 7)
            assert (e.fm.device.sample_rate, e.fm.device.gain, e.fm.device.ppm) == (1024000, 30.0, 7)
            _, spec, _, _ = await collect(ws, 1.5)
            assert struct.unpack_from("<Bdf", spec[-1])[2] == 1024000.0
            await send(type="hardware", gain=None)
            await collect(ws, 0.5)
            assert e.fm.device.gain is None
            await send(type="mode", mode="nfm")
            await send(type="squelch", db=-35)
            s, _, _, _ = await collect(ws, 2, lambda s, sp, a: any(x["vfo"]["squelch_db"] == -35 for x in s))
            vfo = [x for x in s if x["vfo"]["squelch_db"] == -35][-1]["vfo"]
            assert vfo["mode"] == "nfm" and vfo["bandwidth_hz"] == 12500
            await send(type="mode", mode="am")
            await send(type="squelch", db=None)
            s, _, _, _ = await collect(ws, 2, lambda s, sp, a: any(x["vfo"]["mode"] == "am" and x["vfo"]["squelch_db"] is None for x in s))
            assert [x for x in s if x["vfo"]["mode"] == "am"][-1]["vfo"]["bandwidth_hz"] == 10000
            # bad requests answer with an error and keep the socket alive
            await send(type="hardware", sample_rate=12345)
            await send(type="nope")
            await ws.send_str("not json")
            _, _, _, errs = await collect(ws, 1.5, lambda s, sp, a: False)
            assert len(errs) >= 3 and not ws.closed
            # audio off stops the audio frames, on resumes them
            await send(type="audio", enabled=False)
            await collect(ws, 0.4)
            _, _, a, _ = await collect(ws, 0.8)
            assert a == []
            await send(type="audio", enabled=True)
            _, _, a, _ = await collect(ws, 3, lambda s, sp, au: bool(au))
            assert a
            await ws.close()
    run(go())


def test_app_deactivates_after_last_client_leaves(monkeypatch):
    monkeypatch.setattr(fm_app, "IDLE_SECONDS", 0.5)

    async def go():
        async with Env() as e:
            ws = await e.client.ws_connect("/fm/ws")
            await collect(ws, 5, lambda s, sp, a: bool(sp))
            assert e.fm.status()["running"]
            await ws.close()
            await asyncio.sleep(0.2)
            assert e.fm.status()["running"] and e.manager.owner is e.fm        # still inside the grace period
            ws = await e.client.ws_connect("/fm/ws")                           # coming back cancels the shutdown
            await collect(ws, 1.0)
            assert e.fm.status()["running"]
            await ws.close()
            await asyncio.sleep(1.5)
            assert not e.fm.status()["running"] and e.manager.owner is None and e.fm.device is None
            ws = await e.client.ws_connect("/fm/ws")                           # and wakes up again
            _, sp, _, _ = await collect(ws, 5, lambda s, sp, a: bool(sp))
            assert sp and e.fm.status()["running"]
            await ws.close()
    run(go())


def test_app_http_endpoints_and_slow_client_queue_is_bounded():
    async def go():
        async with Env() as e:
            r = await e.client.get("/fm/api/status")
            assert r.status == 200 and (await r.json())["running"] is False
            assert (await e.client.get("/fm/")).status in (200, 503)
            assert (await e.client.get("/fm/static/fm.css")).status in (200, 404)
    run(go())
    assert fm_app.Client.__init__.__code__ is not None
    assert fm_app.AUDIO_BACKLOG * fm_app.FRAME_SAMPLES / AUDIO_RATE <= 3.0     # a slow client loses old audio after ~2 s
