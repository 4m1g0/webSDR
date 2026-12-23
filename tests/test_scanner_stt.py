"""Transcription: hallucination filter, voice gate, bounded queue, backend selection (no model is ever loaded)."""
import subprocess
import sys
import threading
import time

import numpy as np
import pytest

from websdr.apps.scanner import stt as S
from websdr.apps.scanner.dsp import voice_gate
from websdr.apps.scanner.store import LogStore, WavWriter


def speechlike(seconds=3.0, seed=0):
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * 16000)) / 16000
    f0 = 120 + 30 * np.sin(2 * np.pi * 0.7 * t)
    x = sum(np.sin(2 * np.pi * f0 * k * t) / k for k in range(1, 12))
    env = np.clip(np.sin(2 * np.pi * 3.5 * t), 0, 1) ** 0.5
    return (0.3 * env * x / 4 + 0.002 * rng.standard_normal(len(t))).astype(np.float32)


def test_hallucination_filter():
    ok = lambda t, **k: S.clean_transcript(t, 5.0, **k)
    for bad in ("", "  ", "...", "Subtítulos realizados por la comunidad de Amara.org", "Gracias por ver el video", "Thanks for watching!",
                "[Música]", "♪♪", "hola hola hola hola hola hola", "no no no no no no no no", "uno dos uno dos uno dos uno dos uno dos",
                "www.example.com", "Gracias."):
        assert ok(bad)[0] == "", bad
    assert ok("Unidad dos, aquí central: ¿me recibes? Cambio.")[0].startswith("Unidad dos")
    assert ok("Roger, repito, repito: acceso norte cerrado")[0]                  # a legitimate single repetition survives
    assert ok("x" * 400)[0] == ""                                                # absurd characters per second
    assert ok("hola qué tal", no_speech=0.95, confidence=0.2)[0] == ""
    assert ok("hola qué tal", no_speech=0.95, confidence=0.9)[0] != ""           # confident text is kept even if no-speech is high
    assert ok("Subtítulos por la comunidad")[1] == "known hallucination"


def test_voice_gate_rejects_noise_and_tones_accepts_speechlike():
    rng = np.random.default_rng(1)
    noise = (0.2 * rng.standard_normal(48000)).astype(np.float32)
    tone = (0.3 * np.sin(2 * np.pi * 1000 * np.arange(48000) / 16000)).astype(np.float32)
    hum = (0.3 * np.sin(2 * np.pi * 88.5 * np.arange(48000) / 16000)).astype(np.float32) + 0.003 * noise
    assert not voice_gate(noise)[0]
    assert not voice_gate(np.zeros(48000, np.float32))[0]
    assert not voice_gate(hum)[0]                                                 # CTCSS tone alone is not speech
    assert not voice_gate(speechlike(0.3))[0]                                     # too short
    ok, info = voice_gate(speechlike(3.0))
    assert ok and info["voiced_s"] >= 0.5
    assert not voice_gate(tone)[0]                                                # a steady tone (beacon, carrier) has no modulation


class Slow(S.FakeTranscriber):
    def __init__(self):
        super().__init__()
        self.gate = threading.Event()
        self.texts = []

    def transcribe(self, w, lang):
        self.gate.wait(10)
        r = super().transcribe(w, lang)
        self.texts.append(r.text)
        return r


def make_jobs(tmp_path, store, n):
    jobs = []
    for i in range(n):
        p = store.new_path(1e9 + i, 446e6, "nfm")
        w = WavWriter(p, 16000)
        w.write((speechlike(2.0, i) * 32767).astype("<i2"))
        w.close()
        row = store.add(t_start=1e9 + i, t_end=1e9 + i + 2, freq_hz=446000000 + i, mode="nfm", duration_s=2.0, rate=16000,
                        path=store.rel(p), bytes=p.stat().st_size)
        jobs.append(S.Job(row["id"], str(p), 16000, 2.0))
    return jobs


def test_queue_overload_drops_oldest_counts_and_never_blocks(tmp_path):
    store = LogStore(tmp_path)
    tr = Slow()
    cfg = {"stt": {"enabled": True, "backend": "fake", "model": "x", "language": "auto", "queue": 3, "allow_download": False}}
    svc = S.SttService(store, lambda: cfg, factory=lambda b, m, a: tr)
    svc.start()
    jobs = make_jobs(tmp_path, store, 10)
    svc.submit(jobs[0])
    for _ in range(100):                                                         # the worker is now busy with job 0
        if svc.busy:
            break
        time.sleep(0.02)
    t0 = time.monotonic()
    for j in jobs[1:]:
        svc.submit(j)
    assert time.monotonic() - t0 < 1.0                                           # submit never blocks the scan loop
    assert svc.dropped >= 6
    tr.gate.set()
    assert svc.wait_idle(15)
    done = {r["id"]: r["stt_status"] for r in store.query({}, limit=100)[0]}
    statuses = list(done.values())
    assert statuses.count("dropped") == svc.dropped and statuses.count("done") + statuses.count("dropped") == 10
    assert done[jobs[0].tid] == "done" and done[jobs[-1].tid] == "done"           # the newest jobs survive, the oldest are dropped
    assert done[jobs[1].tid] == "dropped"
    assert svc.info()["dropped"] == svc.dropped
    svc.stop()


def test_pipeline_filters_hallucinations_and_gates_noise(tmp_path):
    store = LogStore(tmp_path)
    scripted = ["Subtítulos realizados por la comunidad de Amara.org", "Unidad tres en posición, cambio"]
    tr = S.FakeTranscriber(script=scripted)
    cfg = {"stt": {"enabled": True, "backend": "fake", "model": "x", "language": "es", "queue": 8, "allow_download": False}}
    svc = S.SttService(store, lambda: cfg, factory=lambda b, m, a: tr)
    j = make_jobs(tmp_path, store, 2)
    p = store.new_path(5e8, 446e6, "nfm")                                        # a noise-only recording
    w = WavWriter(p, 16000)
    w.write((np.random.default_rng(3).standard_normal(32000) * 4000).astype("<i2"))
    w.close()
    row = store.add(t_start=5e8, t_end=5e8 + 2, freq_hz=446e6, mode="nfm", duration_s=2.0, rate=16000, path=store.rel(p), bytes=1)
    r1, r2 = svc.process(j[0]), svc.process(j[1])
    rn = svc.process(S.Job(row["id"], str(p), 16000, 2.0))
    assert (r1["stt_status"], r1["text"]) == ("filtered", "") and "known hallucination" in r1["stt_reason"]
    assert (r2["stt_status"], r2["text"], r2["language"]) == ("done", "Unidad tres en posición, cambio", "es") and r2["confidence"] == 0.9
    assert rn["stt_status"] == "no_speech" and tr.calls == 2                      # the model was not even run on the noise
    assert store.query({"q": "posicion"})[1] == 1


def test_unavailable_backend_is_a_clear_state_not_a_crash(tmp_path):
    store = LogStore(tmp_path)
    tr = S.FakeTranscriber(fail=S.SttUnavailable("offline: model 'base' not available (no network)"))
    cfg = {"stt": {"enabled": True, "backend": "fake", "model": "base", "language": "auto", "queue": 4, "allow_download": True}}
    now = [0.0]
    svc = S.SttService(store, lambda: cfg, factory=lambda b, m, a: tr, clock=lambda: now[0])
    j = make_jobs(tmp_path, store, 3)
    r = svc.process(j[0])
    assert r["stt_status"] == "unavailable" and "offline" in r["stt_reason"] and r["path"]       # audio is kept
    assert tr.calls == 1
    assert svc.process(j[1])["stt_status"] == "unavailable" and tr.calls == 1                    # backoff: not retried per job
    now[0] = 100.0
    tr.fail = None
    assert svc.process(j[2])["stt_status"] == "done"
    assert svc.last_error.startswith("offline")
    cfg["stt"]["enabled"] = False
    assert svc.process(j[0])["stt_status"] == "disabled"


def test_whisper_is_the_only_real_engine_and_nothing_is_imported_early():
    code = ("import sys; import websdr.apps.scanner.app, websdr.apps.scanner.stt as s; "
            "assert not any(m.split('.')[0] in ('ctranslate2','tokenizers','faster_whisper','av','torch') for m in sys.modules); "
            "t = s.select_transcriber('auto','tiny'); assert t.name == 'whisper' and not t.is_ready(); "
            "assert 'ctranslate2' not in sys.modules; print('lazy')")
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, cwd=str(__import__("pathlib").Path(__file__).parent.parent))
    assert "lazy" in out.stdout, out.stderr
    assert isinstance(S.select_transcriber("whisper", "base"), S.WhisperTranscriber)
    assert isinstance(S.select_transcriber("garbage", "base"), S.WhisperTranscriber)      # nothing else can be selected by accident
    assert isinstance(S.select_transcriber("null"), S.NullTranscriber)
    assert S.NullTranscriber().transcribe(np.zeros(1), "es") == ("", None, "es")
    assert set(S.BACKENDS) == {"whisper", "null", "fake"}


def test_whisper_without_network_is_a_clear_offline_state(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBSDR_MODELS_DIR", str(tmp_path / "m"))
    monkeypatch.setenv("WEBSDR_MODEL_URL", "http://127.0.0.1:9/{size}/{file}")           # nothing listens there
    tr = S.WhisperTranscriber("tiny")
    with pytest.raises(S.SttUnavailable, match="offline"):
        tr.load()
    assert tr.status == "offline" and not tr.is_ready()
    off = S.WhisperTranscriber("tiny", allow_download=False)
    with pytest.raises(S.SttUnavailable, match="downloading is disabled"):
        off.load()


def test_jobs_wait_while_the_model_is_not_ready_and_are_requeued(tmp_path):
    store = LogStore(tmp_path)

    class Late(S.FakeTranscriber):
        ready = False

        def is_ready(self):
            return self.ready

        def progress(self):
            return {"state": "downloading", "message": "Downloading the 'base' speech model"}

        def load(self):
            self.ready = True

    tr = Late()
    cfg = {"stt": {"enabled": True, "backend": "fake", "model": "x", "language": "es", "queue": 8, "allow_download": False}}
    svc = S.SttService(store, lambda: cfg, factory=lambda b, m, a: tr)
    j = make_jobs(tmp_path, store, 2)
    r = svc.process(j[0])
    assert r["stt_status"] == "unavailable" and "Downloading" in r["stt_reason"] and tr.calls == 0
    svc.start()                                                                  # the setup thread loads the model...
    assert svc.wait_idle(1) or True
    for _ in range(100):
        if store.get(j[0].tid)["stt_status"] == "done":
            break
        time.sleep(0.1)
    assert store.get(j[0].tid)["stt_status"] == "done"                          # ...and the waiting recording is transcribed
    svc.stop()


def test_audio_preparation_bandpasses_and_normalises():
    t = np.arange(32000) / 16000
    hum = 0.2 * np.sin(2 * np.pi * 50 * t)
    voice = 0.01 * np.sin(2 * np.pi * 1000 * t)
    hiss = 0.01 * np.sin(2 * np.pi * 7000 * t)
    y = S.prepare_audio((hum + voice + hiss).astype(np.float32))
    spec = np.abs(np.fft.rfft(y))
    f = np.fft.rfftfreq(len(y), 1 / 16000)
    at = lambda hz: spec[np.argmin(abs(f - hz))]
    assert at(50) < 0.02 * at(1000) and at(7000) < 0.05 * at(1000)
    assert 0.5 < np.abs(y).max() <= 1.0                                         # quiet audio is brought up to a usable level
    assert len(S.prepare_audio(np.zeros(100, np.float32))) == 100
