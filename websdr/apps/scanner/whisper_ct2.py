"""Our own thin Whisper runtime: log-mel features in numpy, the CTranslate2 model, the Hugging Face ``tokenizers``
tokenizer, and a stdlib model downloader.  It needs only ``ctranslate2``, ``tokenizers`` and numpy (no ``faster-whisper``,
no ``av``, no ``huggingface_hub``).

* ``ensure_deps``   one-time automatic ``pip install ctranslate2 tokenizers`` into the running environment if missing.
* ``ensure_model``  downloads the CTranslate2-converted model (``Systran/faster-whisper-<size>``) with plain ``urllib``:
                    resumable (HTTP Range), atomic (``.part`` then rename), size and SHA-256 checked against the headers
                    Hugging Face sends, with a progress object for the UI.
* ``WhisperRuntime`` features -> language detection -> greedy decoding without timestamps, 30 s windows.
Models live in ``~/.local/share/websdr/models/faster-whisper-<size>/`` (``$WEBSDR_MODELS_DIR``)."""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

log = logging.getLogger("websdr.scanner.whisper")

PIP_SPEC = ["ctranslate2>=4.0", "tokenizers>=0.21,<0.24"]       # tokenizers 1.x dropped the API we use
SIZES = ("tiny", "base", "small", "medium")
MODEL_INFO = [      # download size of the int8-capable CTranslate2 conversion; speed is a rough guide for a laptop CPU
    {"id": "tiny", "download_mb": 75, "note": "fastest, least accurate"},
    {"id": "base", "download_mb": 145, "note": "fast, decent on clear speech"},
    {"id": "small", "download_mb": 484, "note": "best balance for noisy radio; about 3x faster than real time on a 16-core desktop"},
    {"id": "medium", "download_mb": 1530, "note": "slightly better, but only about real time on that CPU: needs a fast machine"},
]
REQUIRED_FILES = ("config.json", "tokenizer.json", "vocabulary.txt", "model.bin")      # vocabulary.json is accepted too
URL_TEMPLATE = "https://huggingface.co/Systran/faster-whisper-{size}/resolve/main/{file}"
SAMPLE_RATE, N_FFT, HOP, CHUNK_S = 16000, 400, 160, 30
N_SAMPLES = SAMPLE_RATE * CHUNK_S


class WhisperUnavailable(RuntimeError):
    """Cannot run now (offline, dependency cannot be installed, ...); the message is meant for the UI."""


def models_dir() -> Path:
    return Path(os.environ.get("WEBSDR_MODELS_DIR") or (Path.home() / ".local" / "share" / "websdr" / "models"))


def model_dir(size: str, root: Path | None = None) -> Path:
    return (root or models_dir()) / f"faster-whisper-{size}"


def model_ready(size: str, root: Path | None = None) -> bool:
    d = model_dir(size, root)
    have = lambda f: (d / f).is_file() or (f == "vocabulary.txt" and (d / "vocabulary.json").is_file())
    return all(have(f) for f in REQUIRED_FILES) and (d / "model.bin").stat().st_size > 1_000_000


class Progress:
    """Thread-safe progress of the one-time setup (dependency install, model download, model load) for the UI."""

    def __init__(self) -> None:
        self._l = threading.Lock()
        self.state, self.message = "idle", ""          # idle | installing | downloading | loading | ready | offline | error
        self.file, self.done, self.total, self.speed = "", 0, 0, 0.0
        self._t = time.monotonic()
        self._last = (self._t, 0)

    def set(self, state: str | None = None, message: str | None = None, **kw) -> None:
        with self._l:
            if state is not None:
                self.state = state
            if message is not None:
                self.message = message
            for k, v in kw.items():
                setattr(self, k, v)

    def bytes(self, done: int, total: int, file: str) -> None:
        now = time.monotonic()
        with self._l:
            self.file, self.done, self.total = file, done, total
            t0, d0 = self._last
            if now - t0 >= 0.5:
                self.speed = max(0.0, (done - d0) / (now - t0))
                self._last = (now, done)

    def as_dict(self) -> dict:
        with self._l:
            return {"state": self.state, "message": self.message, "file": self.file, "done": self.done, "total": self.total,
                    "speed": round(self.speed)}


# ------------------------------------------------------------------------------------------------- dependencies
def deps_present() -> bool:
    return all(importlib.util.find_spec(m) is not None for m in ("ctranslate2", "tokenizers"))


def ensure_deps(progress: Progress | None = None, runner=None) -> None:
    """Import ctranslate2 and tokenizers; if either is missing run ``<this python> -m pip install`` once and retry.
    Raises `WhisperUnavailable` with a readable message (never a traceback).  Blocking: call it from a worker thread."""
    progress = progress or Progress()

    def importable() -> bool:
        importlib.invalidate_caches()
        try:
            importlib.import_module("ctranslate2")
            importlib.import_module("tokenizers")
            return True
        except Exception:
            for m in ("ctranslate2", "tokenizers"):                     # a half imported package must not stay cached
                sys.modules.pop(m, None)
            return False

    if importable():
        return
    if os.environ.get("WEBSDR_STT_OFFLINE"):
        raise WhisperUnavailable("speech engine (ctranslate2, tokenizers) is not installed and automatic setup is disabled")
    progress.set("installing", "Installing the speech engine (ctranslate2, tokenizers)...")
    cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--prefer-binary", *PIP_SPEC]
    try:
        r = (runner or subprocess.run)(cmd, capture_output=True, text=True, timeout=1800, stdin=subprocess.DEVNULL)
    except Exception as e:
        progress.set("error", f"could not run pip: {e}")
        raise WhisperUnavailable(f"could not install the speech engine automatically: {e}")
    if r.returncode != 0:
        tail = " ".join((r.stderr or r.stdout or "").strip().splitlines()[-2:])[:300]
        progress.set("error", f"pip failed: {tail}")
        raise WhisperUnavailable(f"could not install the speech engine automatically (pip: {tail}). "
                                 f"Run: {sys.executable} -m pip install {' '.join(PIP_SPEC)}")
    if not importable():
        progress.set("error", "installed but cannot be imported")
        raise WhisperUnavailable("the speech engine was installed but cannot be imported; restart websdr")
    progress.set("idle", "speech engine installed")


# ------------------------------------------------------------------------------------------------- download
class _Capture(urllib.request.HTTPRedirectHandler):
    """Remember the headers of the redirect Hugging Face answers with (X-Linked-Size / X-Linked-ETag live there)."""

    def __init__(self) -> None:
        self.headers: dict = {}

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        for k in ("x-linked-size", "x-linked-etag"):
            if headers.get(k):
                self.headers[k] = headers[k]
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def download_file(url: str, dest: Path, progress: Progress | None = None, timeout: float = 30.0, label: str | None = None) -> None:
    """Download ``url`` to ``dest`` (resumable, atomic, verified).  Raises `WhisperUnavailable` on network trouble: the
    ``.part`` file is kept, so the next call resumes."""
    progress = progress or Progress()
    label = label or dest.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    start = part.stat().st_size if part.exists() else 0
    cap = _Capture()
    opener = urllib.request.build_opener(cap)
    req = urllib.request.Request(url, headers={"User-Agent": "websdr-scanner", **({"Range": f"bytes={start}-"} if start else {})})
    try:
        resp = opener.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code == 416 and start:                                 # nothing left to fetch: the .part is complete (or stale)
            part.unlink(missing_ok=True)
            raise WhisperUnavailable(f"download of {label} restarted (stale partial file)")
        raise WhisperUnavailable(f"download of {label} failed: HTTP {e.code}")
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise WhisperUnavailable(f"offline: cannot reach the model server ({getattr(e, 'reason', e)})")
    with resp:
        if resp.status == 206:
            m = re.match(r"bytes (\d+)-\d+/(\d+|\*)", resp.headers.get("Content-Range", ""))
            total = int(m.group(2)) if m and m.group(2) != "*" else None
            if m and int(m.group(1)) != start:
                raise WhisperUnavailable("the server answered with an unexpected range")
        else:                                                      # 200: no range support, start from scratch
            start = 0
            total = int(resp.headers["Content-Length"]) if resp.headers.get("Content-Length") else None
        mode = "ab" if start else "wb"
        done = start
        try:
            with open(part, mode) as f:
                while True:
                    b = resp.read(1 << 17)
                    if not b:
                        break
                    f.write(b)
                    done += len(b)
                    progress.bytes(done, total or done, label)
        except (OSError, urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise WhisperUnavailable(f"download of {label} interrupted at {done / 1e6:.1f} MB ({e}); it will resume")
        except Exception as e:                                      # http.client.IncompleteRead and friends
            raise WhisperUnavailable(f"download of {label} interrupted at {done / 1e6:.1f} MB ({type(e).__name__}); it will resume")
    linked = cap.headers.get("x-linked-size")
    expect = int(linked) if linked and linked.isdigit() else total
    if expect is not None and part.stat().st_size != expect:
        if part.stat().st_size > expect:
            part.unlink(missing_ok=True)
        raise WhisperUnavailable(f"download of {label} incomplete ({part.stat().st_size} of {expect} bytes); it will resume")
    etag = (cap.headers.get("x-linked-etag") or "").strip('"')
    if re.fullmatch(r"[0-9a-f]{64}", etag) and _sha256(part) != etag:
        part.unlink(missing_ok=True)
        raise WhisperUnavailable(f"checksum mismatch for {label}: the file was discarded, it will be downloaded again")
    os.replace(part, dest)


def ensure_model(size: str, progress: Progress | None = None, allow_download: bool = True, root: Path | None = None) -> Path:
    """Directory of the model ``size`` (downloading it if needed and allowed)."""
    if size not in SIZES:
        raise WhisperUnavailable(f"unknown model {size!r} (use one of {', '.join(SIZES)})")
    progress = progress or Progress()
    d = model_dir(size, root)
    if model_ready(size, root):
        return d
    if not allow_download or os.environ.get("WEBSDR_STT_OFFLINE"):
        raise WhisperUnavailable(f"offline: model '{size}' is not downloaded and downloading is disabled")
    mirror = os.environ.get("WEBSDR_MODEL_URL") or URL_TEMPLATE            # e.g. a local mirror: http://host/{size}/{file}
    progress.set("downloading", f"Downloading the '{size}' speech model (first use only)...")
    try:
        for f in REQUIRED_FILES:
            if (d / f).is_file():
                continue
            try:
                download_file(mirror.format(size=size, file=f), d / f, progress, label=f"{size}/{f}")
            except WhisperUnavailable as e:
                if f != "vocabulary.txt" or "404" not in str(e):
                    raise
                download_file(mirror.format(size=size, file="vocabulary.json"), d / "vocabulary.json", progress,
                              label=f"{size}/vocabulary.json")
    except WhisperUnavailable as e:
        progress.set("offline" if str(e).startswith("offline") else "error", str(e))
        raise
    progress.set("idle", "")
    return d


# ------------------------------------------------------------------------------------------------- features
def _mel_filters(n_mels: int = 80, sr: int = SAMPLE_RATE, n_fft: int = N_FFT) -> np.ndarray:
    """Slaney-scale, Slaney-normalised mel filterbank (what Whisper uses; same as ``librosa.filters.mel``)."""
    def hz2mel(f):
        f = np.asarray(f, dtype=np.float64)
        lin = f / (200.0 / 3)
        return np.where(f >= 1000.0, 15.0 + np.log(np.maximum(f, 1e-9) / 1000.0) / (math.log(6.4) / 27.0), lin)

    def mel2hz(m):
        m = np.asarray(m, dtype=np.float64)
        return np.where(m >= 15.0, 1000.0 * np.exp((math.log(6.4) / 27.0) * (m - 15.0)), (200.0 / 3) * m)

    fft_f = np.linspace(0, sr / 2, 1 + n_fft // 2)
    pts = mel2hz(np.linspace(hz2mel(0.0), hz2mel(sr / 2), n_mels + 2))
    fdiff = np.diff(pts)
    ramps = pts[:, None] - fft_f[None, :]
    lower = -ramps[:-2] / fdiff[:-1, None]
    upper = ramps[2:] / fdiff[1:, None]
    w = np.maximum(0, np.minimum(lower, upper))
    w *= (2.0 / (pts[2:n_mels + 2] - pts[:n_mels]))[:, None]
    return w.astype(np.float32)


_FILTERS: dict[int, np.ndarray] = {}


def log_mel(audio: np.ndarray, n_mels: int = 80, pad_to: int = N_SAMPLES) -> np.ndarray:
    """Whisper log-mel spectrogram ``(n_mels, frames)`` of 16 kHz float audio, zero padded to ``pad_to`` samples."""
    x = np.asarray(audio, dtype=np.float32)
    if pad_to and len(x) < pad_to:
        x = np.pad(x, (0, pad_to - len(x)))
    win = np.hanning(N_FFT + 1)[:-1].astype(np.float32)
    xp = np.pad(x, (N_FFT // 2, N_FFT // 2), mode="reflect")
    frames = np.lib.stride_tricks.sliding_window_view(xp, N_FFT)[::HOP]
    mag = np.abs(np.fft.rfft(frames * win, axis=1)) ** 2
    mag = mag[:-1].T                                                  # drop the last frame
    if n_mels not in _FILTERS:
        _FILTERS[n_mels] = _mel_filters(n_mels)
    spec = np.log10(np.maximum(_FILTERS[n_mels] @ mag, 1e-10))
    spec = np.maximum(spec, spec.max() - 8.0)
    return ((spec + 4.0) / 4.0).astype(np.float32)


# ------------------------------------------------------------------------------------------------- the model
class WhisperRuntime:
    def __init__(self, path: Path, threads: int = 4) -> None:
        import ctranslate2
        from tokenizers import Tokenizer
        self.path = Path(path)
        cfg = json.loads((self.path / "config.json").read_text())
        self.suppress = [int(i) for i in cfg.get("suppress_ids", [])]
        pp = self.path / "preprocessor_config.json"
        self.n_mels = int(json.loads(pp.read_text()).get("feature_size", 80)) if pp.exists() else 80
        self.tok = Tokenizer.from_file(str(self.path / "tokenizer.json"))
        self.model = ctranslate2.models.Whisper(str(self.path), device="cpu", compute_type="int8", intra_threads=threads,
                                                inter_threads=1)
        tid = self.tok.token_to_id
        self.sot, self.eot = tid("<|startoftranscript|>"), tid("<|endoftext|>")
        self.transcribe_id, self.notimestamps = tid("<|transcribe|>"), tid("<|notimestamps|>")
        self.multilingual = self.model.is_multilingual
        self.no_speech: float | None = None

    def _features(self, chunk: np.ndarray):
        import ctranslate2
        return ctranslate2.StorageView.from_array(np.ascontiguousarray(log_mel(chunk, self.n_mels)[None]))

    def detect_language(self, audio: np.ndarray) -> str:
        res = self.model.detect_language(self._features(audio[:N_SAMPLES]))[0]
        tok = res[0][0] if isinstance(res[0], (tuple, list)) else res[0].language
        return str(tok).strip("<|>")

    def transcribe(self, audio: np.ndarray, language: str | None, prompt: str = "") -> tuple[str, float | None, str]:
        audio = np.asarray(audio, dtype=np.float32)
        if len(audio) < 1600:
            return "", None, language or ""
        if self.multilingual and not language:
            language = self.detect_language(audio)
        initial, prompt = (prompt or "").strip(), [self.sot]
        if self.multilingual:
            lid = self.tok.token_to_id(f"<|{language}|>")
            if lid is None:
                raise WhisperUnavailable(f"language '{language}' is not supported by Whisper")
            prompt += [lid, self.transcribe_id]
        prompt.append(self.notimestamps)
        if initial:                                                  # "previous text" the model should continue in the style of
            sop = self.tok.token_to_id("<|startofprev|>")
            if sop is not None:
                ids = self.tok.encode(" " + initial.strip(), add_special_tokens=False).ids[-200:]
                prompt = [sop] + ids + prompt
        texts, scores, weights, ns = [], [], [], []
        for a in range(0, len(audio), N_SAMPLES):
            chunk = audio[a:a + N_SAMPLES]
            if len(chunk) < 1600:
                break
            r = self.model.generate(self._features(chunk), [prompt], beam_size=1, num_hypotheses=1, max_length=max(32, min(224, 440 - len(prompt))),
                                    return_scores=True, return_no_speech_prob=True, suppress_blank=True,
                                    suppress_tokens=self.suppress)[0]
            ids = [i for i in r.sequences_ids[0] if i < self.eot]
            texts.append(self.tok.decode(ids, skip_special_tokens=True).strip())
            if ids and r.scores:
                scores.append(float(r.scores[0]))
                weights.append(len(chunk))
            ns.append(float(getattr(r, "no_speech_prob", 0.0) or 0.0))
        text = " ".join(t for t in texts if t).strip()
        conf = math.exp(float(np.average(scores, weights=weights))) if scores else None
        self.no_speech = float(np.mean(ns)) if ns else 1.0
        return text, conf, language or ""
