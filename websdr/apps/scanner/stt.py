"""Speech-to-text for the scanner.  The only real engine is OpenAI Whisper (the genuine Whisper weights, converted for
CTranslate2) run by our own thin runtime in `whisper_ct2`: nothing has to be installed by hand.  The package dependencies
come with the project, a missing one repairs itself (one automatic ``pip install``), and the model downloads itself on first
use (``~/.local/share/websdr/models``).  `NullTranscriber` and `FakeTranscriber` exist for tests and demo mode only.

``Transcriber.transcribe(wav16k, language) -> (text, confidence, language)`` where ``wav16k`` is float32 mono 16 kHz,
``language`` is an ISO code or None (auto-detect) and ``confidence`` is 0..1 or None.  The probability of "no speech"
of the model is left in ``transcriber.last_no_speech`` and the initial prompt in ``transcriber.prompt``.

Setup (dependencies, model download, model load) runs in its own thread, never in the scan loop or the event loop; while it
runs, recordings wait in the log as "unavailable" and are transcribed automatically when the model is ready."""
from __future__ import annotations

import collections
import logging
import re
import threading
import time
from pathlib import Path
from typing import NamedTuple

import numpy as np

from .dsp import resample_to_16k, voice_gate
from .channels import DEFAULT_STT_PROMPT
from .store import read_wav
from .whisper_ct2 import MODEL_INFO, Progress, SIZES, WhisperRuntime, WhisperUnavailable, ensure_deps, ensure_model, models_dir  # noqa: F401

log = logging.getLogger("websdr.scanner.stt")

MODELS = SIZES
SttUnavailable = WhisperUnavailable


class Transcript(NamedTuple):
    text: str
    confidence: float | None
    language: str


def prepare_audio(x: np.ndarray, lo: float = 150.0, hi: float = 3800.0, sr: int = 16000) -> np.ndarray:
    """What Whisper gets: voice-band band-pass (zero-phase, smooth edges) and a normalised level.  Radio audio is
    often quiet, rumbly and hissy; this is a light clean-up, not noise reduction."""
    x = np.asarray(x, dtype=np.float32)
    if len(x) < 400:
        return x
    n = 1 << int(np.ceil(np.log2(len(x))))
    X = np.fft.rfft(x, n)
    f = np.fft.rfftfreq(n, 1 / sr)
    g = np.clip((f - lo * 0.7) / (lo * 0.3), 0, 1) * np.clip((hi * 1.1 - f) / (hi * 0.1), 0, 1)
    y = np.fft.irfft(X * g, n)[:len(x)].astype(np.float32)
    ref = float(np.percentile(np.abs(y), 99.5))
    if ref > 1e-5:
        y *= min(0.7 / ref, 40.0)
    return np.clip(y, -1.0, 1.0)


class Transcriber:
    name = "base"

    def __init__(self, model: str = "base", allow_download: bool = True) -> None:
        self.model_name, self.allow_download = model, allow_download
        self.last_no_speech: float | None = None
        self.prompt = ""
        self.status = "idle"            # idle | installing | downloading | loading | ready | offline | error

    def is_ready(self) -> bool:
        return True

    def progress(self) -> dict | None:
        return None

    def load(self) -> None:
        """Prepare the model (may install / download); raises `SttUnavailable`."""

    def transcribe(self, wav16k: np.ndarray, language: str | None) -> Transcript:
        raise NotImplementedError

    def close(self) -> None:
        pass


class NullTranscriber(Transcriber):
    """No transcription: the log keeps the audio and metadata only."""
    name = "null"

    def transcribe(self, wav16k, language):
        return Transcript("", None, language or "")


class FakeTranscriber(Transcriber):
    """Deterministic backend for tests and demo mode.  ``script`` is a list of texts (or `Transcript`s / callables taking
    the audio) used in turn, then the generic text; ``delay`` simulates processing time."""
    name = "fake"

    def __init__(self, model: str = "fake", allow_download: bool = False, script=None, delay: float = 0.0,
                 fail: Exception | None = None) -> None:
        super().__init__(model, allow_download)
        self.script = list(script or [])
        self.delay, self.fail = delay, fail
        self.calls = 0
        self.last_no_speech = 0.05

    def transcribe(self, wav16k, language):
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        if self.delay:
            time.sleep(self.delay)
        item = self.script.pop(0) if self.script else f"[demo] transmission of {len(wav16k) / 16000:.1f} s"
        if callable(item):
            item = item(wav16k)
        if isinstance(item, tuple):
            return Transcript(*item)
        return Transcript(str(item), 0.9, language or "es")



class WhisperTranscriber(Transcriber):
    """OpenAI Whisper (CTranslate2, int8, CPU) through `whisper_ct2`."""
    name = "whisper"

    def __init__(self, model="base", allow_download=True) -> None:
        self._progress = Progress()
        super().__init__(model, allow_download)
        self._rt: WhisperRuntime | None = None
        self._lock = threading.Lock()

    @property
    def status(self) -> str:
        return "ready" if self._rt is not None else self._progress.state

    @status.setter
    def status(self, v: str) -> None:
        self._progress.set(v)

    def is_ready(self) -> bool:
        return self._rt is not None

    def progress(self) -> dict:
        return self._progress.as_dict()

    def load(self) -> None:
        with self._lock:
            if self._rt is not None:
                return
            try:
                ensure_deps(self._progress)
                path = ensure_model(self.model_name, self._progress, self.allow_download)
                self._progress.set("loading", f"Loading the '{self.model_name}' model...")
                import os
                self._rt = WhisperRuntime(path, threads=max(1, min(4, (os.cpu_count() or 2) // 2)))
            except WhisperUnavailable:
                raise
            except Exception as e:
                self._progress.set("error", f"the speech model cannot be loaded: {e}"[:300])
                raise WhisperUnavailable(f"the speech model cannot be loaded: {e}"[:300])
            self._progress.set("ready", "")

    def transcribe(self, wav16k, language):
        self.load()
        text, conf, lang = self._rt.transcribe(wav16k, language, self.prompt)
        self.last_no_speech = self._rt.no_speech
        return Transcript(text, conf, lang or language or "")


BACKENDS = {"whisper": WhisperTranscriber, "null": NullTranscriber, "fake": FakeTranscriber}


def select_transcriber(backend: str = "whisper", model: str = "base", allow_download: bool = True) -> Transcriber:
    """The transcriber for a configuration (loads nothing).  Whisper is the only real engine; "auto" means Whisper."""
    cls = BACKENDS.get(backend, WhisperTranscriber)
    return cls(model, allow_download)


# ------------------------------------------------------------------------------------------------- hallucinations
_PATTERNS = [re.compile(p) for p in (
    r"subtitulos? (realizados?|creados?|hechos?|por|de) ", r"subtitulado por", r"amara\.org", r"comunidad de amara",
    r"gracias por (ver|vernos|su atencion|escuchar|vuestra)", r"no olvides suscribirte", r"suscribete", r"dale (like|a me gusta)",
    r"thanks? for (watching|listening)", r"thank you for (watching|listening)", r"please subscribe", r"subtitles? (by|made)",
    r"^(\[|\()?(musica|music|applause|aplausos|risas|silencio|silence|ruido|noise)(\]|\))?\W*$", r"www\.", r"\.com\b",
    r"sous-titres?", r"untertitel", r"♪", r"^\W*(you|bye|gracias|thank you|ok)\W*$",
)]


def _tokens(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def clean_transcript(text: str, duration_s: float = 0.0, confidence: float | None = None, no_speech: float | None = None,
                     min_no_speech: float = 0.8) -> tuple[str, str]:
    """Returns ``(text, reason)``: the cleaned text, or ``("", why)`` when it looks like a Whisper hallucination:
    empty, known boilerplate ("Subtítulos realizados por ...", "Gracias por ver"), a repeated word/phrase loop, far too
    many characters for the duration, or a high no-speech probability."""
    from .store import normalize
    t = (text or "").strip()
    if not t or not re.search(r"\w", t):
        return "", "empty"
    norm = normalize(t)
    for p in _PATTERNS:
        if p.search(norm):
            return "", "known hallucination"
    tok = _tokens(norm)
    if len(tok) >= 4:
        top = collections.Counter(tok).most_common(1)[0][1]
        if top >= 4 and top / len(tok) > 0.6:
            return "", "repeated token"
        for n in (2, 3, 4):                                    # a phrase repeated back to back
            if len(tok) >= 3 * n:
                grams = [tuple(tok[i:i + n]) for i in range(0, len(tok) - n + 1)]
                c = collections.Counter(grams).most_common(1)[0]
                if c[1] >= 4 and c[1] * n / len(tok) > 0.6:
                    return "", "repeated phrase"
    if duration_s > 0 and len(t) / max(duration_s, 0.5) > 28:
        return "", "too many characters for the duration"
    if no_speech is not None and no_speech >= min_no_speech and (confidence is None or confidence < 0.6):
        return "", f"no-speech probability {no_speech:.2f}"
    return t, ""


# ------------------------------------------------------------------------------------------------- the worker
class Job(NamedTuple):
    tid: int
    path: str                   # absolute
    rate: int
    duration_s: float
    store: object = None        # the LogStore of the row (default: the service's own); the TETRA tab shares this service
    always: bool = False        # transcribe even when the scanner's own "transcribe" switch is off (TETRA has its own)


class SttService:
    """Worker thread + bounded queue.  ``submit`` never blocks: when the queue is full the OLDEST job is dropped (its
    row is marked ``dropped``; "retranscribe" can queue it again) and counted."""

    BACKOFF_S = 60.0

    def __init__(self, store, get_cfg, on_update=None, factory=select_transcriber, clock=time.monotonic) -> None:
        self.store, self.get_cfg, self.on_update, self.factory, self.clock = store, get_cfg, on_update, factory, clock
        self.listeners = [on_update] if on_update else []      # row-changed callbacks (the scanner and the TETRA tab)
        self.stores = [store]                                  # every log that may have rows waiting for the model
        self.demand = []                                       # extra "I need the model" predicates (e.g. TETRA transcription on)
        self._q: collections.deque[Job] = collections.deque()
        self._cv = threading.Condition()
        self._stop = False
        self._thread: threading.Thread | None = None
        self.tr: Transcriber | None = None
        self._tr_key: tuple | None = None
        self.dropped = 0
        self.done = 0
        self.errors = 0
        self.busy = False
        self.last_error = ""
        self.rtf: float | None = None            # processing seconds per second of audio (EMA)
        self._offline_until = 0.0

    # ---- control
    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop = False
            self._thread = threading.Thread(target=self._run, name="scanner-stt", daemon=True)
            self._thread.start()
            threading.Thread(target=self._setup_loop, name="scanner-stt-setup", daemon=True).start()

    def stop(self, timeout: float = 3.0) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout)

    def submit(self, job: Job) -> bool:
        """Queue a job; returns False if an older job had to be dropped to make room."""
        cap = int(self.get_cfg().get("stt", {}).get("queue", 16))
        dropped_old = None
        with self._cv:
            while len(self._q) >= max(1, cap):
                dropped_old = self._q.popleft()
                self.dropped += 1
                self._mark(dropped_old.tid, "dropped", "queue overloaded", dropped_old.store)
            self._q.append(job)
            self._cv.notify()
        return dropped_old is None

    def pending(self) -> int:
        with self._cv:
            return len(self._q) + (1 if self.busy else 0)

    def wait_idle(self, timeout: float = 10.0) -> bool:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if self.pending() == 0:
                return True
            time.sleep(0.02)
        return False

    def info(self) -> dict:
        cfg = self.get_cfg().get("stt", {})
        tr = self.tr
        return {"enabled": bool(cfg.get("enabled")), "engine": "OpenAI Whisper", "backend": tr.name if tr else cfg.get("backend"),
                "model": cfg.get("model"), "language": cfg.get("language"), "prompt": cfg.get("prompt", ""), "default_prompt": DEFAULT_STT_PROMPT,
                "state": ("disabled" if not cfg.get("enabled") else (tr.status if tr else "idle")),
                "progress": tr.progress() if tr else None, "models": MODEL_INFO, "models_dir": str(models_dir()),
                "queued": self.pending(), "dropped": self.dropped, "done": self.done, "errors": self.errors,
                "last_error": self.last_error, "rtf": None if self.rtf is None else round(self.rtf, 3)}

    # ---- internals
    def add_listener(self, fn) -> None:
        if fn not in self.listeners:
            self.listeners.append(fn)

    def add_store(self, store) -> None:
        if all(store is not x for x in self.stores):
            self.stores.append(store)

    def _emit(self, row) -> None:
        for fn in list(self.listeners):
            try:
                fn(row)
            except Exception:
                log.exception("row listener failed")

    def _mark(self, tid, status, reason="", store=None) -> None:
        try:
            st = store or self.store
            st.set_status(tid, status, reason)
            self._emit(st.get(tid))
        except Exception:
            log.exception("could not update the log")

    def _transcriber(self) -> Transcriber:
        cfg = self.get_cfg().get("stt", {})
        key = (cfg.get("backend"), cfg.get("model"), bool(cfg.get("allow_download")))
        if self.tr is None or key != self._tr_key:
            if self.tr is not None:
                self.tr.close()
            self.tr = self.factory(cfg.get("backend", "whisper"), cfg.get("model", "base"), bool(cfg.get("allow_download", True)))
            self._tr_key = key
            self._offline_until = 0.0
        return self.tr

    def _setup_loop(self) -> None:
        """Install / download / load the model in the background as soon as transcription is enabled, and retry later
        when offline, so the first recording does not have to wait for it."""
        retry_at = 0.0
        while True:
            with self._cv:
                if self._stop:
                    return
                self._cv.wait(1.0)
                if self._stop:
                    return
            try:
                if not (self.get_cfg().get("stt", {}).get("enabled") or any(d() for d in self.demand)):
                    continue
                tr = self._transcriber()
                if tr.is_ready() or self.clock() < retry_at:
                    continue
                tr.load()
                self.last_error = ""
                self._offline_until = 0.0
                self._requeue_waiting()
            except SttUnavailable as e:
                self.last_error = str(e)
                retry_at = self.clock() + self.BACKOFF_S
                log.warning("speech-to-text setup: %s", e)
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"[:300]
                retry_at = self.clock() + self.BACKOFF_S
                log.exception("speech-to-text setup failed")

    def _requeue_waiting(self) -> None:
        """Recordings that arrived while the model was not ready are transcribed now."""
        cap = int(self.get_cfg().get("stt", {}).get("queue", 16))
        for st in list(self.stores):
            for r in st.pending(limit=cap):
                if r["stt_status"] != "unavailable":
                    continue
                p = st.abs(r["path"])
                if p is not None and p.exists():
                    st.set_status(r["id"], "pending")
                    self.submit(Job(r["id"], str(p), r["rate"], r["duration_s"], st, r.get("source") == "tetra"))

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._q and not self._stop:
                    self._cv.wait(0.5)
                if self._stop:
                    return
                job = self._q.popleft()
                self.busy = True
            try:
                self.process(job)
            except Exception as e:
                log.exception("transcription job failed")
                self.errors += 1
                self.last_error = f"{type(e).__name__}: {e}"[:300]
                self._mark(job.tid, "error", self.last_error, job.store)
            finally:
                self.busy = False

    def process(self, job: Job) -> dict | None:
        """Handle one job synchronously (the worker calls this; tests may too)."""
        st = job.store or self.store
        cfg = self.get_cfg().get("stt", {})
        if not cfg.get("enabled") and not job.always:
            self._mark(job.tid, "disabled", "transcription is off", st)
            return st.get(job.tid)
        pcm, rate = read_wav(job.path)
        x = resample_to_16k(pcm, rate)
        ok, info = voice_gate(x)
        if not ok:
            r = st.update_stt(job.tid, status="no_speech", reason=f"voice gate: {info['voiced_s']} s voiced, "
                                      f"flatness {info['flatness']}", ms=0)
            self._emit(r)
            return r
        tr = self._transcriber()
        if isinstance(tr, NullTranscriber):
            self._mark(job.tid, "disabled", "no transcription backend (null)", st)
            return st.get(job.tid)
        if self.clock() < self._offline_until:
            self._mark(job.tid, "unavailable", self.last_error, st)
            return st.get(job.tid)
        if not tr.is_ready():                            # the setup thread is installing / downloading / loading
            pr = tr.progress() or {}
            self._mark(job.tid, "unavailable", pr.get("message") or self.last_error or "the speech model is being prepared", st)
            return st.get(job.tid)
        lang = cfg.get("language", "auto")
        lang = None if lang in (None, "", "auto") else lang
        t0 = time.monotonic()
        try:
            tr.prompt = str(cfg.get("prompt") or "")
            text, conf, lg = tr.transcribe(prepare_audio(x), lang)
        except SttUnavailable as e:
            self.last_error = str(e)
            self._offline_until = self.clock() + self.BACKOFF_S
            log.warning("speech-to-text unavailable: %s", e)
            self._mark(job.tid, "unavailable", str(e), st)
            return st.get(job.tid)
        el = time.monotonic() - t0
        if job.duration_s > 0:
            r = el / job.duration_s
            self.rtf = r if self.rtf is None else 0.7 * self.rtf + 0.3 * r
        ns = getattr(tr, "last_no_speech", None)
        clean, why = clean_transcript(text, job.duration_s, conf, ns)
        self.done += 1
        if why:
            row = st.update_stt(job.tid, text="", confidence=conf, no_speech=ns, language=lg or "", status="filtered",
                                        reason=f"{why}: {text.strip()[:120]}", ms=int(el * 1000))
        else:
            row = st.update_stt(job.tid, text=clean, confidence=conf, no_speech=ns, language=lg or "", status="done",
                                        ms=int(el * 1000))
        self._emit(row)
        return row
