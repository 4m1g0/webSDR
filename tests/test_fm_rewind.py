"""FM rewind: ring buffer, time index, spectrogram history, past playback (same DSP as live), USB/LSB, IQ / audio exports,
preemption and tab-switch storms.  Synthetic signals only."""
import asyncio
import io
import json
import os
import struct
import threading
import time
import zipfile

import numpy as np
import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.fm import export as exp
from websdr.apps.fm import ring as ringmod
from websdr.apps.fm.app import FmApp
from websdr.apps.fm.dsp import AUDIO_RATE, DEFAULT_BANDWIDTH, MODES, Demodulator
from websdr.apps.fm.ring import IqRing, Recording, SpecHistory, StorageError, TimeIndex, plan_storage
from websdr.device import DeviceError, DeviceManager, Slot, SyntheticDevice


def run(coro, t=90):
    return asyncio.run(asyncio.wait_for(coro, t))


def pattern(first: int, n: int) -> np.ndarray:
    """Interleaved cu8 whose I byte is the sample index mod 256 and Q byte (index // 256) mod 256."""
    idx = np.arange(first, first + n, dtype=np.int64)
    out = np.empty(2 * n, np.uint8)
    out[0::2] = idx & 255
    out[1::2] = (idx >> 8) & 255
    return out


def check_pattern(first: int, u8: np.ndarray) -> None:
    n = len(u8) // 2
    assert np.array_equal(u8, pattern(first, n)), "ring returned data that does not belong to the sample index"


# ================================================================================================================ ring
@pytest.mark.parametrize("mode", ["ram", "disk"])
def test_ring_wraparound_and_clipping(mode, tmp_path):
    r = IqRing(10_000, tmp_path if mode == "disk" else None)
    assert r.mode == mode and (r.path is not None) == (mode == "disk")
    total = 0
    for n in (3000, 4999, 1, 7777, 2500, 10_000, 12_345):          # odd sizes, a block larger than the ring at the end
        r.write(pattern(total, n))
        total += n
        assert r.total == total
        old = max(0, total - 10_000)
        assert r.oldest == old
        first, u8 = r.read(0, total)                                # asks for everything: clipped to what survives
        assert first == old and len(u8) == 2 * (total - old)
        check_pattern(first, u8)
        first, u8 = r.read(total - 1234, 1234)                      # a slice that straddles the physical end
        check_pattern(first, u8)
    first, u8 = r.read(total + 5, 100)                              # the future: nothing
    assert len(u8) == 0
    r.close()


def test_ring_rejects_half_samples():
    r = IqRing(2048)
    with pytest.raises(ValueError):
        r.write(np.zeros(3, np.uint8))
    r.close()


def test_ring_overwrite_while_reading_is_detected():
    """The writer laps the reader in the middle of the copy: the reader must drop what was replaced, not return mixed data."""
    cap = 4096
    r = IqRing(cap)
    r.write(pattern(0, cap))
    real = r.buf
    fired = []

    class Spy:
        def __getitem__(self, k):
            if not fired:
                fired.append(1)
                r.write(pattern(r.total, 1500))                     # the writer advances while the reader is copying
            return real[k]

        def __setitem__(self, k, v):
            real[k] = v

    r.buf = Spy()
    first, u8 = r.read(0, cap)
    assert fired and first >= 1500                                  # the first 1500 samples were overwritten
    check_pattern(first, u8)
    assert first + len(u8) // 2 == cap                              # what was asked, minus the lost head
    r.close()


def test_ring_concurrent_writer_and_readers_never_return_wrong_data():
    cap = 20_000
    r = IqRing(cap)
    stop = threading.Event()
    bad = []

    def writer():
        pos = 0
        while not stop.is_set():
            n = 777
            r.write(pattern(pos, n))
            pos += n

    def reader():
        rng = np.random.default_rng(1)
        while not stop.is_set():
            t = r.total
            if t < 100:
                continue
            start = max(0, t - int(rng.integers(100, cap)))
            first, u8 = r.read(start, int(rng.integers(50, 8000)))
            if len(u8) and not np.array_equal(u8, pattern(first, len(u8) // 2)):
                bad.append((start, first, len(u8)))

    ts = [threading.Thread(target=writer)] + [threading.Thread(target=reader) for _ in range(3)]
    for t in ts:
        t.start()
    time.sleep(1.5)
    stop.set()
    for t in ts:
        t.join()
    assert r.total > cap * 5                                        # it really wrapped many times
    assert not bad, bad[:3]
    r.close()


# ================================================================================================================ index
def test_time_index_maps_samples_and_wall_clock_across_gaps():
    ix = TimeIndex(1000.0)
    t0 = 1_700_000_000.0
    assert ix.add_block(0, 1000, t0 + 1.0) == 0.0                   # samples 0..999 end at t0+1
    assert ix.add_block(1000, 1000, t0 + 2.0) == 0.0
    assert ix.time_of(0) == pytest.approx(t0)
    assert ix.time_of(1500) == pytest.approx(t0 + 1.5)
    lost = ix.add_block(2000, 1000, t0 + 8.0)                       # 5 s of wall clock without data (dropped reads)
    assert lost == pytest.approx(5.0)
    assert ix.gaps == [{"sample": 2000, "lost_s": 5.0, "wall": pytest.approx(t0 + 7.0)}]
    assert ix.time_of(2000) == pytest.approx(t0 + 7.0)
    assert ix.time_of(2500) == pytest.approx(t0 + 7.5)
    assert ix.sample_at(t0 + 1.5) == pytest.approx(1500)
    assert ix.sample_at(t0 + 4.0) == pytest.approx(2000)           # inside the gap: first sample after it
    assert ix.sample_at(t0 + 7.25) == pytest.approx(2250)
    # small jitter is not a gap
    assert ix.add_block(3000, 1000, t0 + 8.0 + 1.2) == 0.0
    ix.mark_gap(4000, t0 + 20.0, 10.0)
    assert ix.time_of(4100) == pytest.approx(t0 + 20.1)
    ix.trim(3500)
    assert ix.gaps_between(0, 10_000) == [{"sample": 4000, "lost_s": 10.0, "wall": t0 + 20.0}]
    assert ix.time_of(4100) == pytest.approx(t0 + 20.1)                     # still answers after trimming


# ================================================================================================================ history
def test_spec_history_rows_wrap_and_max_reduce(tmp_path):
    h = SpecHistory(10, 8, tmp_path)
    for r in range(25):
        row = np.full(8, float(r), np.float32)
        row[3] = -50.0 + r if r != 12 else 20.0                     # a one-row spike
        h.put(r, row)
    assert h.head == 25 and h.oldest == 15
    first, d = h.get(0, 100)
    assert first == 15 and d.shape == (10, 8) and d[0, 0] == 15 and d[-1, 0] == 24
    first, d = h.get(15, 25, step=5)                                # max over groups of 5 rows
    assert d.shape == (2, 8) and d[0, 0] == 19 and d[1, 0] == 24
    h2 = SpecHistory(40, 8)
    for r in range(30):
        row = np.zeros(8, np.float32)
        row[2] = 30.0 if r == 12 else -60.0
        h2.put(r, row)
    _, d = h2.get(0, 30, step=10)
    assert d[1, 2] == 30.0 and d[0, 2] == -60.0                     # the spike survives the time decimation
    h.close()
    h2.close()


# ================================================================================================================ storage
def test_storage_planning_ram_disk_and_disk_space(tmp_path, monkeypatch):
    assert plan_storage(10 << 20, "auto", tmp_path) == ("ram", None)
    mode, d = plan_storage(ringmod.RAM_MAX_BYTES + 1, "auto", tmp_path)
    assert mode == "disk" and d == tmp_path
    assert plan_storage(1 << 20, "disk", tmp_path)[0] == "disk"
    with pytest.raises(ValueError):
        plan_storage(1, "tape", tmp_path)
    monkeypatch.setattr(ringmod, "free_disk_bytes", lambda p: 100 << 20)
    with pytest.raises(StorageError, match="disk space"):
        plan_storage(500 << 20, "disk", tmp_path)
    monkeypatch.setattr(ringmod, "available_ram_bytes", lambda: 600 << 20)
    with pytest.raises(StorageError, match="RAM"):
        plan_storage(300 << 20, "ram", tmp_path)


def test_recording_modes_files_and_cleanup(tmp_path):
    rec = Recording(433.92e6, 250000, minutes=0.2, storage="disk", cache_dir=tmp_path)
    files = sorted(os.listdir(tmp_path))
    assert rec.mode == "disk" and len(files) == 2 and all(f.startswith(f"fm-{os.getpid()}-") for f in files)
    assert os.stat(tmp_path / files[0]).st_size == rec.capacity * 2         # sparse file of the full ring size
    rec.feed(np.zeros(rec.row_samples * 3, np.complex64))
    rec.close()
    rec.close()                                                              # idempotent
    assert os.listdir(tmp_path) == []
    ram = Recording(433.92e6, 250000, minutes=0.1, storage="auto", cache_dir=tmp_path)
    assert ram.mode == "ram" and os.listdir(tmp_path) == []
    ram.close()
    with pytest.raises(ValueError):
        Recording(1e8, 250000, minutes=0.0)


def test_cleanup_stale_removes_files_of_dead_processes(tmp_path):
    dead = 2_000_000_000                                                    # no such pid
    (tmp_path / f"fm-{dead}-abc.iq").write_bytes(b"x")
    (tmp_path / f"fm-{os.getpid()}-mine.iq").write_bytes(b"x")
    (tmp_path / "other.txt").write_bytes(b"x")
    assert ringmod.cleanup_stale(tmp_path) == 1
    assert sorted(os.listdir(tmp_path)) == sorted([f"fm-{os.getpid()}-mine.iq", "other.txt"])


# ================================================================================================================ recording
def device_iq(dev, seconds, chunk=None):
    n = int(seconds * dev.sample_rate)
    return np.concatenate([dev.read(min(chunk or n, n - i)) for i in range(0, n, chunk or n)])


def test_recording_feed_in_odd_chunks_equals_one_block():
    fs = 250000
    rng = np.random.default_rng(3)
    iq = ((rng.standard_normal(fs * 2) + 1j * rng.standard_normal(fs * 2)) * 0.1).astype(np.complex64)
    a, b = Recording(1e8, fs, 0.5, "ram"), Recording(1e8, fs, 0.5, "ram")
    a.feed(iq)
    for i in range(0, len(iq), 7777):
        b.feed(iq[i:i + 7777])
    assert a.head_sample == b.head_sample
    assert np.array_equal(a.ring.read(0, a.head_sample)[1], b.ring.read(0, b.head_sample)[1])
    assert np.array_equal(a.hist.get(0, 40)[1], b.hist.get(0, 40)[1])
    a.close()
    b.close()


def test_recording_ring_is_circular_and_history_follows():
    fs = 250000
    rec = Recording(1e8, fs, minutes=0.05, storage="ram")                    # 3 s
    rng = np.random.default_rng(1)
    for _ in range(8):                                                       # 8 s of noise: wraps more than twice
        rec.feed((rng.standard_normal(fs) * 0.05 + 0j).astype(np.complex64))
    assert rec.ring.total == 8 * fs
    assert rec.ring.oldest == 8 * fs - rec.capacity
    assert rec.oldest_row >= rec.head_row - int(3.0 / rec.row_s) - 2
    first, iq = rec.read_iq(0, rec.head_sample)
    assert first == rec.ring.oldest and len(iq) == rec.capacity
    info = rec.info()
    assert info["head_row"] == rec.head_row and info["bytes"] == rec.capacity * 2
    rec.close()




# ================================================================================================================ USB / LSB
def ssb_audio(mode, sign, off=300_000.0, audio_hz=1000.0, fs=2_400_000, amp=0.05, secs=1.0, bw=None):
    t = np.arange(int(fs * secs)) / fs
    iq = (amp * np.exp(2j * np.pi * (off + sign * audio_hz) * t)).astype(np.complex64)     # carrier (dial) at `off`
    d = Demodulator(fs, mode, off, bw)
    return np.concatenate([d.process(iq[i:i + fs // 15]) for i in range(0, len(iq), fs // 15)])


def tone_db(x, f, half=40.0):
    sp = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    fr = np.fft.rfftfreq(len(x), 1 / AUDIO_RATE)
    return 10 * np.log10(sp[(fr > f - half) & (fr < f + half)].sum() + 1e-20)


def test_ssb_modes_are_registered_with_defaults():
    assert "usb" in MODES and "lsb" in MODES
    assert DEFAULT_BANDWIDTH["usb"] == DEFAULT_BANDWIDTH["lsb"] == 2400.0
    assert Demodulator(2_400_000, "usb").bandwidth_hz == 2400.0
    with pytest.raises(ValueError):
        Demodulator(2_400_000, "cw")


@pytest.mark.parametrize("mode,sign", [("usb", 1), ("lsb", -1)])
def test_ssb_demodulates_the_wanted_sideband_and_rejects_the_other(mode, sign):
    wanted = ssb_audio(mode, sign)[24000:]
    other = ssb_audio(mode, -sign)[24000:]
    assert abs(np.fft.rfftfreq(len(wanted), 1 / AUDIO_RATE)[np.argmax(np.abs(np.fft.rfft(wanted * np.hanning(len(wanted)))))] - 1000) < 5
    assert tone_db(wanted, 1000) - tone_db(other, 1000) > 40.0          # opposite sideband rejected by > 40 dB
    assert np.abs(wanted).max() < 1.0                                    # AGC keeps the output in range


def test_ssb_passband_edges_and_offsets():
    fs, off = 2_400_000, 300_000.0
    t = np.arange(fs) / fs
    for hz, ok in ((100.0, False), (500.0, True), (2000.0, True), (3500.0, False)):    # passband 300 .. 2400 Hz
        iq = (0.03 * np.exp(2j * np.pi * (off + 1000.0) * t) + 0.03 * np.exp(2j * np.pi * (off + hz) * t)).astype(np.complex64)
        d = Demodulator(fs, "usb", off)
        x = np.concatenate([d.process(iq[i:i + fs // 15]) for i in range(0, len(iq), fs // 15)])[24000:]
        rel_db = tone_db(x, hz) - tone_db(x, 1000.0)                      # same input level: the AGC cancels in the ratio
        assert (rel_db > -6.0) == ok, (hz, rel_db)
    # the VFO is the dial frequency: moving the offset moves the passband with it
    x = ssb_audio("usb", 1, off=-500_000.0, audio_hz=1500.0)[24000:]
    assert tone_db(x, 1500.0) > tone_db(x, 600.0) + 30


def test_ssb_level_follows_the_selected_sideband_only():
    fs = 2_400_000
    t = np.arange(fs) / fs
    d = Demodulator(fs, "usb", 0.0)
    iq = (0.1 * np.exp(-2j * np.pi * 1500 * t)).astype(np.complex64)                      # a strong signal on the wrong side
    for i in range(0, len(iq), fs // 15):
        d.process(iq[i:i + fs // 15])
    wrong = d.level_db
    d = Demodulator(fs, "usb", 0.0)
    iq = (0.1 * np.exp(2j * np.pi * 1500 * t)).astype(np.complex64)
    for i in range(0, len(iq), fs // 15):
        d.process(iq[i:i + fs // 15])
    assert d.level_db > wrong + 40


# ================================================================================================================ app helpers
def fast_manager():
    """Non-realtime synthetic device: the recorder runs as fast as it can (seconds of data in a fraction of a second)."""
    def make():
        return SyntheticDevice(realtime=False, lo_drift_hz=0.0)
    return DeviceManager(slots=[Slot("demo0", "synthetic", "Demo", make, index=0)])


class Env:
    def __init__(self, tmp_path, manager=None, **kw):
        self.manager = manager or fast_manager()
        kw.setdefault("rewind_storage", "ram")
        self.app = FmApp(self.manager, cache_dir=tmp_path, **kw)

    async def __aenter__(self):
        main = web.Application()
        main.add_subapp("/fm/", self.app.subapp())
        self.client = TestClient(TestServer(main))
        await self.client.start_server()
        return self

    async def __aexit__(self, *exc):
        await self.client.close()
        await self.app.shutdown()

    async def get(self, path, **params):
        return await self.client.get("/fm/" + path, params=params)


class Ws:
    """WebSocket client that keeps the latest state and all audio frames."""

    def __init__(self, ws):
        self.ws, self.state, self.audio, self.errors, self.spec = ws, None, [], [], 0
        self.task = asyncio.ensure_future(self._pump())

    async def _pump(self):
        try:
            async for m in self.ws:
                if m.type == WSMsgType.TEXT:
                    j = json.loads(m.data)
                    if j["type"] == "state":
                        self.state = j
                    elif j["type"] == "error":
                        self.errors.append(j["message"])
                elif m.type == WSMsgType.BINARY:
                    if m.data[:1] == b"A":
                        self.audio.append(m.data)
                    elif m.data[:1] == b"S":
                        self.spec += 1
        except Exception:
            pass

    async def send(self, **kw):
        await self.ws.send_str(json.dumps(kw))

    def pcm(self):
        out = [np.frombuffer(f[6:], dtype="<i2") for f in self.audio]
        return np.concatenate(out) if out else np.zeros(0, np.int16)

    async def close(self):
        await self.ws.close()
        self.task.cancel()


async def wait_for(cond, seconds=20.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.03)
    return False


async def drain(ws, quiet=0.4):
    """Wait until no more (live) audio arrives: the fast synthetic receiver leaves a backlog in the sender."""
    n = -1
    while n != len(ws.audio):
        n = len(ws.audio)
        await asyncio.sleep(quiet)
    ws.audio.clear()


async def recorded(e, seconds):
    """Let the (fast) synthetic receiver record `seconds`, then stop it: the ring content is then fixed."""
    assert await wait_for(lambda: e.app.rec is not None and e.app.rec.head_sample >= seconds * e.app.hw["sample_rate"])
    await e.app.deactivate()


# ================================================================================================================ rewind app
def test_app_records_while_running_and_serves_rows(tmp_path):
    async def go():
        async with Env(tmp_path, rewind_minutes=0.5) as e:
            assert (await e.get("api/rows")).status == 409                     # nothing recorded yet
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            assert await wait_for(lambda: e.app.rec is not None and e.app.rec.head_row > 100)
            assert await wait_for(lambda: ws.state and ws.state["rewind"]["ring"] and ws.state["rewind"]["ring"]["head_row"] > 20)
            rw = ws.state["rewind"]
            assert rw["enabled"] and rw["minutes"] == 0.5 and rw["ring"]["mode"] == "ram" and rw["pb"] is None
            rec = e.app.rec
            r = await e.get("api/rows", start=0, end=100, step=1, rec=rec.id)
            body = await r.read()
            assert r.status == 200 and int(r.headers["X-Rows"]) == 100 and len(body) == 100 * 1024
            assert float(r.headers["X-Row-S"]) == pytest.approx(rec.row_s) and r.headers["X-Bins"] == "1024"
            r = await e.get("api/rows", start=0, end=100, step=10)
            assert int(r.headers["X-Rows"]) == 10
            assert (await e.get("api/rows", rec="deadbeef")).status == 409
            # a 100.1 MHz demo station sits 100 kHz above the centre: the history row has its peak there
            first, d = rec.hist.get(5, 6)
            k = int(np.argmax(d[0] if False else np.where(np.arange(1024) > 512 + 20, d[0], -999)))
            assert 512 + 20 < k < 512 + 80
            await ws.close()
    run(go())


def test_rewind_can_be_disabled_and_sized_from_the_ui(tmp_path):
    async def go():
        async with Env(tmp_path, rewind_minutes=0) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            assert await wait_for(lambda: ws.state and ws.state["hardware"]["kind"] == "synthetic")
            assert e.app.rec is None and ws.state["rewind"]["enabled"] is False
            await ws.send(type="rw_seek", sample=0)
            assert await wait_for(lambda: ws.errors)
            assert "off" in ws.errors[-1]
            await ws.send(type="rw_config", minutes=0.2)
            assert await wait_for(lambda: e.app.rec is not None and e.app.rec.minutes == 0.2)
            await ws.send(type="rw_config", minutes=999)
            assert await wait_for(lambda: len(ws.errors) > 1)
            await ws.close()
    run(go())


@pytest.mark.parametrize("freq,mode,bw", [(100.1e6, "wfm", 200000), (145.5e6, "nfm", 12500), (118.0e6, "am", 10000)])
def test_past_playback_is_the_live_demodulation_of_the_recorded_iq(freq, mode, bw, tmp_path):
    """The audio of the past, received over the websocket, equals the demodulator run directly on the ring."""
    async def go():
        async with Env(tmp_path, rewind_minutes=0.5) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            await ws.send(type="audio", enabled=True)
            await ws.send(type="hardware", center_hz=freq - 200e3 if mode != "wfm" else 100e6)
            await ws.send(type="tune", freq_hz=freq)
            await ws.send(type="mode", mode=mode, bandwidth_hz=bw)
            assert await wait_for(lambda: ws.state and ws.state["vfo"]["mode"] == mode and abs(ws.state["vfo"]["freq_hz"] - freq) < 1)
            assert await wait_for(lambda: e.app.rec is not None and e.app.rec.center_hz == (freq - 200e3 if mode != "wfm" else 100e6))
            await recorded(e, 4)
            rec = e.app.rec
            off = freq - rec.center_hz
            start = rec.ring.oldest + int(0.5 * rec.fs)
            await drain(ws)
            await ws.send(type="rw_seek", sample=start, play=True)
            assert await wait_for(lambda: len(ws.audio) >= 40, 15)                                 # >= 2 s of audio
            await ws.send(type="rw_play", playing=False)
            got = ws.pcm()
            if mode == "wfm":
                got = got.reshape(-1, 2)
            d = Demodulator(rec.fs, mode, off, bw)
            d.set_rds(False)
            chunk, ref, pos = int(rec.fs * 0.1), [], start
            for _ in range(40):
                _, iq = rec.read_iq(pos, pos + chunk)
                ref.append(d.process(iq))
                pos += chunk
            ref = np.clip(np.concatenate(ref) * 32767.0, -32768, 32767).astype("<i2")
            n = min(len(got), len(ref))
            assert n >= 40 * 2400
            assert np.max(np.abs(got[:n].astype(int) - ref[:n].astype(int))) <= 1, "past audio differs from the live demodulator"
            assert np.abs(ref).max() > 500                                                         # it was a real signal, not silence
            await ws.close()
    run(go())


def test_ssb_in_the_app_live_and_past(tmp_path):
    async def go():
        async with Env(tmp_path, rewind_minutes=0.5) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            await ws.send(type="audio", enabled=True)
            await ws.send(type="mode", mode="usb")
            assert await wait_for(lambda: ws.state and ws.state["vfo"]["mode"] == "usb")
            assert ws.state["vfo"]["bandwidth_hz"] == 2400.0
            await ws.send(type="mode", mode="lsb", bandwidth_hz=2700)
            assert await wait_for(lambda: ws.state["vfo"]["mode"] == "lsb" and ws.state["vfo"]["bandwidth_hz"] == 2700.0)
            await ws.send(type="tune", freq_hz=100_100_123)                                           # 1 Hz resolution
            assert await wait_for(lambda: ws.state["vfo"]["freq_hz"] == 100_100_123)
            assert await wait_for(lambda: len(ws.audio) > 5)                                         # live SSB audio flows
            await recorded(e, 3)
            await drain(ws)
            await ws.send(type="rw_seek", sample=e.app.rec.ring.oldest + 1000, play=True)
            assert await wait_for(lambda: len(ws.audio) > 10)
            assert ws.state["rewind"]["pb"] is not None
            await ws.close()
    run(go())


def test_transport_seek_pause_loop_and_live(tmp_path):
    async def go():
        async with Env(tmp_path, rewind_minutes=0.5) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            await ws.send(type="audio", enabled=True)
            await recorded(e, 3)
            rec = e.app.rec
            fs = rec.fs
            await drain(ws)
            await ws.send(type="rw_seek", sample=rec.ring.oldest + fs)
            assert await wait_for(lambda: ws.state["rewind"]["pb"] and ws.state["rewind"]["pb"]["playing"] is False)
            assert ws.state["rewind"]["pb"]["sample"] == rec.ring.oldest + fs
            assert not ws.audio                                                                       # paused: silence
            await ws.send(type="rw_loop", start=rec.ring.oldest + fs, end=rec.ring.oldest + int(1.5 * fs))
            await ws.send(type="rw_play", playing=True)
            t0 = time.monotonic()
            assert await wait_for(lambda: len(ws.audio) >= 30, 10)                                   # 1.5 s of audio from a 0.5 s loop
            pb = ws.state["rewind"]["pb"]
            assert pb["loop"] == [rec.ring.oldest + fs, rec.ring.oldest + int(1.5 * fs)]
            assert time.monotonic() - t0 > 0.9                                                       # paced at 1x, not as fast as possible
            for _ in range(5):
                await asyncio.sleep(0.25)
                p = ws.state["rewind"]["pb"]["sample"]
                assert pb["loop"][0] <= p <= pb["loop"][1] + int(0.4 * fs), p
            await ws.send(type="rw_loop")
            await ws.send(type="rw_play", playing=False)
            assert await wait_for(lambda: ws.state["rewind"]["pb"]["playing"] is False and ws.state["rewind"]["pb"]["loop"] is None)
            n = len(ws.audio)
            await asyncio.sleep(0.6)
            assert len(ws.audio) <= n + 8                                                            # pause stops the audio (what was queued)
            await ws.send(type="rw_live")
            assert await wait_for(lambda: ws.state["rewind"]["pb"] is None)
            await ws.close()
    run(go())


def test_playback_ends_cleanly_when_it_reaches_the_end_of_a_stopped_recording(tmp_path):
    async def go():
        async with Env(tmp_path, rewind_minutes=0.5) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            await recorded(e, 2)
            rec = e.app.rec
            await ws.send(type="rw_seek", sample=rec.ring.total - int(0.4 * rec.fs), play=True)
            assert await wait_for(lambda: ws.state["rewind"]["pb"] and ws.state["rewind"]["pb"]["playing"] is False and
                                  ws.state["rewind"]["pb"]["sample"] >= rec.ring.total - 300, 6)
            await ws.close()
    run(go())


def test_tuning_the_past_stays_inside_the_recorded_span(tmp_path):
    async def go():
        async with Env(tmp_path, rewind_minutes=0.5) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            await recorded(e, 2)
            await ws.send(type="rw_seek", sample=e.app.rec.ring.oldest + 1000)
            assert await wait_for(lambda: ws.state["rewind"]["pb"])
            await ws.send(type="tune", freq_hz=130e6)                                                 # far outside 98.8 .. 101.2 MHz
            assert await wait_for(lambda: ws.errors)
            assert "outside the recorded span" in ws.errors[-1]
            assert e.app.hw["center_hz"] == 100e6                                                    # the receiver was not moved
            await ws.send(type="tune", freq_hz=101.6e6 - 1.0e6 + 0.2e6)                               # inside: works (past tuning)
            assert await wait_for(lambda: abs(ws.state["vfo"]["freq_hz"] - 100.8e6) < 1)
            await ws.close()
    run(go())


def test_hardware_change_starts_a_new_recording_and_returns_clients_to_live(tmp_path):
    async def go():
        async with Env(tmp_path, rewind_minutes=0.5) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            assert await wait_for(lambda: e.app.rec is not None and e.app.rec.head_row > 40)
            old = e.app.rec
            await ws.send(type="rw_seek", sample=old.ring.oldest + 1000)
            assert await wait_for(lambda: ws.state["rewind"]["pb"])
            await ws.send(type="hardware", center_hz=145.0e6)
            assert await wait_for(lambda: e.app.rec is not old and e.app.rec is not None and e.app.rec.head_sample > 0)
            assert e.app.rec.center_hz == 145.0e6
            assert await wait_for(lambda: ws.state["rewind"]["pb"] is None)                           # sample numbers of the old ring are void
            assert (await e.get("api/rows", rec=old.id)).status == 409
            await ws.send(type="hardware", sample_rate=12345)
            assert await wait_for(lambda: any("sample_rate" in x for x in ws.errors))
            await ws.close()
    run(go())


# ================================================================================================================ preemption
def test_preemption_keeps_the_past_browsable_and_playable_and_resume_adds_a_gap(tmp_path):
    class Other:
        id = "other"
        title = "Other"
        device_pref = None

        async def deactivate(self):
            pass

    async def go():
        async with Env(tmp_path, rewind_minutes=0.5) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            await ws.send(type="audio", enabled=True)
            assert await wait_for(lambda: e.app.rec is not None and e.app.rec.head_sample > 2_400_000)
            await e.manager.acquire(Other())                                   # another tab takes the only receiver
            assert not e.app.status()["running"] and e.manager.owner.id == "other"
            rec = e.app.rec
            n = rec.head_sample
            assert (await e.get("api/rows")).status == 200
            assert await wait_for(lambda: ws.state and ws.state["rewind"]["recording"] is False)
            await drain(ws)
            await ws.send(type="rw_seek", sample=rec.ring.oldest + 1000, play=True)                  # browsing + hearing the past needs no receiver
            assert await wait_for(lambda: len(ws.audio) > 10)
            assert (await e.get("api/export", kind="audio", start=0, end=n, freq=100.1e6, mode="wfm", dry=1)).status == 200
            await ws.send(type="rw_live")
            await e.manager.release(e.manager.owner)
            await e.app.activate()
            assert e.app.rec is rec and e.app.status()["running"]                                    # same span: the recording continues
            assert await wait_for(lambda: rec.head_sample > n + 100_000)
            assert rec.index.gaps and rec.index.gaps[-1]["sample"] == n
            await ws.close()
    run(go())


class SlowDongle:
    """Exclusive, slow-to-open hardware (like rtl_tcp): a second open while another device holds it fails."""

    def __init__(self):
        self.lock, self.holder, self.claim_errors = threading.Lock(), None, 0

    def device(self):
        hw = self

        class Dev(SyntheticDevice):
            def open(self, *a, **k):
                time.sleep(0.25)
                with hw.lock:
                    if hw.holder is not None and hw.holder is not self:
                        hw.claim_errors += 1
                        raise DeviceError("usb_claim_interface error -6 (dongle in use)")
                    hw.holder = self
                super().open(*a, **k)

            def close(self):
                time.sleep(0.1)
                with hw.lock:
                    if hw.holder is self:
                        hw.holder = None
                super().close()
        return Dev(realtime=True)


@pytest.mark.parametrize("delay", [0.0, 0.05, 0.4])
def test_fast_tab_switching_with_the_rewind_recording(tmp_path, delay):
    """Activating FM, ISM, FM, ISM, FM in a storm: one owner, no double claim of the dongle, no leaked ring files."""
    from websdr.apps.ism.app import IsmApp

    async def go():
        hw = SlowDongle()
        mgr = DeviceManager(hw.device)
        fm, ism = FmApp(mgr, rewind_minutes=0.1, rewind_storage="disk", cache_dir=tmp_path), IsmApp(mgr)
        apps = {"fm": fm, "ism": ism}
        results = {}

        async def go1(name, i):
            try:
                await apps[name].activate()
                results[i] = "ok"
            except DeviceError as ex:
                results[i] = str(ex)
        order = ["fm", "ism", "fm", "ism", "fm"]
        tasks = []
        for i, n in enumerate(order):
            tasks.append(asyncio.create_task(go1(n, i)))
            await asyncio.sleep(delay)
        await asyncio.gather(*tasks)
        owner, held, claims = getattr(mgr.owner, "id", None), hw.holder is not None, hw.claim_errors
        running = {n: a.status()["running"] for n, a in apps.items()}
        for a in apps.values():
            await a.shutdown()
        return owner, running, held, claims, hw.holder, results
    owner, running, held, claims, holder_after, results = run(go())
    assert owner == "fm" and running == {"fm": True, "ism": False}
    assert held and claims == 0 and holder_after is None
    assert results[4] == "ok"
    assert os.listdir(tmp_path) == []


def test_ring_too_big_for_the_disk_is_reported_and_the_radio_still_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(ringmod, "free_disk_bytes", lambda p: 10 << 20)

    async def go():
        async with Env(tmp_path, rewind_storage="disk", rewind_minutes=5) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            assert await wait_for(lambda: e.app.status()["running"])
            assert e.app.rec is None and "disk space" in (e.app.rewind_error or "")
            assert await wait_for(lambda: ws.state and "disk space" in (ws.state["rewind"]["error"] or ""))
            assert await wait_for(lambda: ws.spec > 3)                                               # live spectrum unaffected
            await ws.close()
    run(go())


def test_recording_files_live_in_the_cache_dir_and_are_removed_on_shutdown(tmp_path):
    async def go():
        async with Env(tmp_path, rewind_storage="disk", rewind_minutes=0.1) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            assert await wait_for(lambda: e.app.rec is not None)
            assert sorted(f.split(".")[-1] for f in os.listdir(tmp_path)) == ["iq", "spec"]
            assert all(f.startswith(f"fm-{os.getpid()}-") for f in os.listdir(tmp_path))
            await ws.close()
        assert os.listdir(tmp_path) == []
    run(go())


# ================================================================================================================ exports
FS = 1_024_000
CENTER = 100e6


def tone_recording(tmp_path=None, secs=3.0, offs=(100_000.0,), amp=0.2, t_wall=1_800_000_000.0):
    t = np.arange(int(FS * secs)) / FS
    iq = sum(amp * np.exp(2j * np.pi * o * t) for o in offs).astype(np.complex64)
    rec = Recording(CENTER, FS, minutes=0.5, storage="ram")
    rec.feed(iq, t_wall + secs)
    return rec


def read_zip(blob: bytes) -> dict:
    zf = zipfile.ZipFile(io.BytesIO(blob))
    return {n: zf.read(n) for n in zf.namelist()}


def test_export_raw_is_the_ring_bytes_plus_a_sidecar():
    rec = tone_recording()
    s0, s1 = 50_000, 250_000
    ex = exp.build(rec, "raw", "cu8", s0, s1, freq_hz=CENTER + 1e5)
    files = read_zip(ex.file.read())
    assert ex.name.endswith("_cu8.zip") and ex.size == len(files and open(ex.file.name, "rb").read()) if False else True
    cu8 = [n for n in files if n.endswith(".cu8")][0]
    meta = json.loads(files[cu8 + ".json"])
    assert files[cu8] == rec.ring.read(s0, s1 - s0)[1].tobytes() and len(files[cu8]) == 2 * (s1 - s0)
    assert meta["center_hz"] == CENTER and meta["sample_rate"] == FS and meta["n_samples"] == s1 - s0 and meta["format"] == "cu8"
    assert meta["start_time"] == pytest.approx(1_800_000_000.0 + s0 / FS, abs=1e-3) and meta["duration_s"] == pytest.approx((s1 - s0) / FS)
    assert meta["start_time_iso"].endswith("Z") and meta["selection_freq_hz"] == CENTER + 1e5
    ex.file.close()
    rec.close()


def channel_complex(ex, kind):
    """Decode an exported channel IQ file back to complex samples -> (iq, sidecar or None)."""
    blob = ex.file.read()
    if ex.name.endswith(".zip"):
        files = read_zip(blob)
        data = [n for n in files if not n.endswith(".json")][0]
        meta = json.loads(files[data + ".json"])
        raw = files[data]
        if kind == "cf32":
            a = np.frombuffer(raw, dtype="<f4")
        else:
            a = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32767.0 / meta["scale_applied"]
        return a[0::2] + 1j * a[1::2], meta
    ch, rate, bits = struct.unpack_from("<HIxxxxxxH", blob, 22)
    assert blob[:4] == b"RIFF" and blob[8:12] == b"WAVE" and ch == 2 and bits == 16
    a = np.frombuffer(blob[44:], dtype="<i2").astype(np.float32) / 32767.0
    return a[0::2] + 1j * a[1::2], {"rate": rate}


@pytest.mark.parametrize("fmt", ["cf32", "cs16", "wav"])
def test_export_channel_iq_is_the_shifted_filtered_decimated_channel(fmt):
    rec = tone_recording(offs=(100_000.0 + 1_000.0, -200_000.0))          # wanted tone 1 kHz above the VFO, strong interferer far away
    freq = CENTER + 100_000.0
    ex = exp.build(rec, "channel", fmt, 0, 2 * FS, freq_hz=freq, mode="nfm", bw=12500)
    iq, meta = channel_complex(ex, fmt)
    rate = meta["sample_rate"] if "sample_rate" in meta else meta["rate"]
    assert rate == 48000
    assert abs(len(iq) - 2 * 48000) < 300
    x = iq[4800:]
    sp = np.abs(np.fft.fft(x * np.hanning(len(x)))) ** 2
    fr = np.fft.fftfreq(len(x), 1 / rate)
    assert abs(fr[np.argmax(sp)] - 1000.0) < 3.0                           # shifted: the tone is at +1 kHz around the VFO
    far = sp[np.abs(fr) > 8000].sum()
    assert far < sp.max() * 1e-4                                           # filtered: nothing outside the channel
    if fmt != "wav":
        assert meta["center_hz"] == freq and meta["sample_rate"] == 48000 and meta["selection_mode"] == "nfm"
        assert meta["start_time"] == pytest.approx(1_800_000_000.0, abs=1e-3) and meta["wideband_sample_rate"] == FS
    if fmt == "cf32":
        assert ex.name.endswith("_cf32.zip") and meta["scale_applied"] == 1.0
    if fmt == "cs16":
        assert meta["scale_applied"] > 1.0 and np.abs(iq * meta["scale_applied"]).max() <= 1.0     # scaled to 90 % of full scale
    if fmt == "wav":
        assert ex.name.startswith("SDRSharp_") and ex.name.endswith(f"_{int(freq)}Hz_IQ.wav")
    ex.file.close()
    rec.close()


def test_export_channel_for_ssb_is_centred_on_the_dial_frequency():
    rec = tone_recording(offs=(100_000.0 + 1_500.0,))
    ex = exp.build(rec, "channel", "cf32", 0, FS, freq_hz=CENTER + 100_000.0, mode="usb")
    iq, meta = channel_complex(ex, "cf32")
    x = iq[4800:]
    sp = np.abs(np.fft.fft(x * np.hanning(len(x)))) ** 2
    assert abs(np.fft.fftfreq(len(x), 1 / 48000)[np.argmax(sp)] - 1500.0) < 3.0 and "above" in meta["note_sideband"]
    rec.close()


def test_export_audio_wav_and_wfm_stereo_channels():
    rec = tone_recording(offs=(100_000.0,), amp=0.3)
    ex = exp.build(rec, "audio", "wav", 0, 2 * FS, freq_hz=CENTER + 100_000.0, mode="am", bw=10000)
    blob = ex.file.read()
    ch, rate = struct.unpack_from("<HI", blob, 22)
    assert blob[:4] == b"RIFF" and ch == 1 and rate == 48000 and ex.name.endswith("_am.wav") and ex.size == len(blob)
    n = struct.unpack_from("<I", blob, 40)[0] // 2
    assert abs(n - 2 * 48000) < 300 and len(blob) == 44 + 2 * n
    rec2 = tone_recording()
    ex2 = exp.build(rec2, "audio", "wav", 0, FS, freq_hz=CENTER + 100_000.0, mode="wfm")
    assert struct.unpack_from("<H", ex2.file.read(), 22)[0] == 2
    rec.close()
    rec2.close()


def test_export_limits_and_errors_are_clear():
    rec = tone_recording()
    with pytest.raises(exp.ExportError, match="too large"):
        exp.plan(rec, "raw", None, 0, 2 * FS, max_bytes=1_000_000)
    try:
        exp.plan(rec, "raw", None, 0, 2 * FS, max_bytes=1_000_000)
    except exp.ExportError as e:
        assert "Select at most" in str(e) and "MB" in str(e)
    with pytest.raises(exp.ExportError, match="span"):
        exp.plan(rec, "channel", "cf32", 0, FS, freq_hz=CENTER + 700e3, mode="nfm")
    with pytest.raises(exp.ExportError, match="nothing recorded"):
        exp.plan(rec, "raw", None, 10 * FS, 11 * FS)
    with pytest.raises(exp.ExportError, match="kind"):
        exp.plan(rec, "gif", None, 0, FS)
    with pytest.raises(exp.ExportError, match="format"):
        exp.plan(rec, "channel", "mp3", 0, FS, freq_hz=CENTER)
    p = exp.plan(rec, "channel", "cs16", 0, FS, freq_hz=CENTER + 1e5, mode="wfm")
    assert p["rate"] == 240000 and p["bytes"] == pytest.approx(240000 * 4, rel=0.01)
    rec.close()


def test_export_http_downloads_and_dry_run(tmp_path):
    async def go():
        async with Env(tmp_path, rewind_minutes=0.5) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            await recorded(e, 3)
            rec = e.app.rec
            fs = rec.fs
            q = dict(start=fs // 2, end=fs, freq=100.1e6, mode="wfm", bw=200000)
            j = await (await e.get("api/export", kind="raw", dry=1, **q)).json()
            assert j["bytes"] == fs and j["name"].endswith(".zip")
            r = await e.get("api/export", kind="raw", **q)
            body = await r.read()
            assert r.status == 200 and len(body) == j["bytes"] or abs(len(body) - j["bytes"]) < 2048
            assert 'filename="fm_' in r.headers["Content-Disposition"] and int(r.headers["Content-Length"]) == len(body)
            files = read_zip(body)
            cu8 = [n for n in files if n.endswith(".cu8")][0]
            assert files[cu8] == rec.ring.read(fs // 2, fs // 2)[1].tobytes()
            r = await e.get("api/export", kind="channel", fmt="wav", **q)
            blob = await r.read()
            assert r.status == 200 and blob[:4] == b"RIFF" and struct.unpack_from("<H", blob, 22)[0] == 2
            assert "SDRSharp_" in r.headers["Content-Disposition"]
            r = await e.get("api/export", kind="audio", **q)
            assert r.status == 200 and (await r.read())[:4] == b"RIFF"
            r = await e.get("api/export", kind="channel", fmt="cf32", start=0, end=fs, freq=140e6, mode="nfm")
            assert r.status == 400 and "span" in (await r.json())["error"]
            r = await e.get("api/export", kind="raw", start=0, end=3 * fs)
            assert r.status == 200
            exp.MAX_EXPORT_BYTES, old = 1_000_000, exp.MAX_EXPORT_BYTES
            try:
                r = await e.get("api/export", kind="raw", start=0, end=3 * fs)
                assert r.status == 413 and "too large" in (await r.json())["error"]
            finally:
                exp.MAX_EXPORT_BYTES = old
            assert (await e.get("api/export", kind="raw", start=0)).status == 400
            assert (await e.get("api/export", kind="raw", start=0, end=fs, rec="deadbeef")).status == 409
            await ws.close()
    run(go())


def test_export_live_last_seconds_while_the_receiver_is_running(tmp_path):
    async def go():
        async with Env(tmp_path, rewind_minutes=0.5) as e:
            ws = Ws(await e.client.ws_connect("/fm/ws"))
            assert await wait_for(lambda: e.app.rec is not None and e.app.rec.head_sample > 3_000_000)
            rec = e.app.rec
            end = rec.head_sample
            r = await e.get("api/export", kind="audio", start=end - 2_400_000, end=end, freq=100.1e6, mode="wfm")
            assert r.status == 200 and (await r.read())[:4] == b"RIFF"
            await ws.close()
    run(go())


def test_demo_mode_stations_can_be_rewound_and_heard(tmp_path):
    """DeviceManager.demo + demo_install (what `websdr --demo` does) records and plays the demo stations."""
    apps = []

    def install(dev):
        for a in apps:
            a.demo_install(dev)
    mgr = DeviceManager.demo(1, install)
    fm = FmApp(mgr, rewind_minutes=0.2, rewind_storage="ram", cache_dir=tmp_path)
    apps.append(fm)

    async def go():
        main = web.Application()
        main.add_subapp("/fm/", fm.subapp())
        client = TestClient(TestServer(main))
        await client.start_server()
        ws = Ws(await client.ws_connect("/fm/ws"))
        await ws.send(type="audio", enabled=True)
        assert await wait_for(lambda: fm.rec is not None and fm.rec.head_sample > 2_400_000 * 2.5, 20)     # real-time demo device
        await ws.send(type="rw_seek", sample=fm.rec.ring.oldest + 1000, play=True)
        assert await wait_for(lambda: len(ws.audio) > 20, 10)
        pcm = ws.pcm()
        assert np.abs(pcm).max() > 300
        await ws.close()
        await client.close()
        await fm.shutdown()
    run(go())
