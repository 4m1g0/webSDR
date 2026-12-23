"""Whisper runtime pieces that need no model: log-mel features, the resumable downloader (against a local HTTP server),
and the dependency self-repair.  Nothing here touches the real network."""
import hashlib
import http.server
import json
import subprocess
import sys
import threading

import numpy as np
import pytest

from websdr.apps.scanner import whisper_ct2 as W


def test_log_mel_shape_range_and_known_filterbank():
    x = (0.3 * np.sin(2 * np.pi * 440 * np.arange(16000 * 3) / 16000)).astype(np.float32)
    m = W.log_mel(x)
    assert m.shape == (80, 3000) and m.dtype == np.float32                      # 30 s window, 100 frames per second
    assert (m.max() - m.min()) <= 2.0 + 1e-4           # clamped 8 log10 units below the peak, scaled by 1/4
    fb = W._mel_filters()
    assert fb.shape == (80, 201) and (fb >= 0).all()
    assert abs(fb[0].argmax() - 1) <= 1 and fb[-1].argmax() > 150               # low filters at low frequencies, last one near 7 kHz
    peak = m[:, 100].argmax()
    assert 8 < peak < 15                                                         # 440 Hz = bin ~11 of the Slaney mel scale
    m2 = W.log_mel(x, pad_to=0)
    assert m2.shape[0] == 80 and m2.shape[1] == 300


class Server:
    """Mimics Hugging Face: /r/<size>/<file> answers 302 with X-Linked-* headers, /b/... serves bytes with Range."""

    def __init__(self, files, truncate_first=False, bad_sha=False, no_range=False):
        self.files, self.truncate, self.bad_sha, self.no_range = files, truncate_first, bad_sha, no_range
        self.ranges, outer = [], self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                parts = self.path.strip("/").split("/")
                data = outer.files.get(parts[-1])
                if data is None:
                    self.send_error(404)
                    return
                if parts[0] == "r":
                    sha = "0" * 64 if outer.bad_sha else hashlib.sha256(data).hexdigest()
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{outer.port}/b/{parts[1]}/{parts[2]}")
                    self.send_header("X-Linked-Size", str(len(data)))
                    self.send_header("X-Linked-ETag", f'"{sha}"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                rng = self.headers.get("Range")
                outer.ranges.append(rng)
                start = int(rng.split("=")[1].split("-")[0]) if rng and not outer.no_range else 0
                body = data[start:]
                if rng and not outer.no_range:
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if outer.truncate and start == 0 and parts[-1] == "model.bin":
                    outer.truncate = False
                    self.wfile.write(body[:len(body) // 3])                   # connection dies mid-file
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def template(self):
        return f"http://127.0.0.1:{self.port}/r/{{size}}/{{file}}"

    def close(self):
        self.httpd.shutdown()


def model_files():
    rng = np.random.default_rng(5)
    return {"config.json": json.dumps({"suppress_ids": [1, 2]}).encode(), "tokenizer.json": b"{}", "vocabulary.txt": b"a\nb\n",
            "model.bin": rng.bytes(1_500_000)}


@pytest.fixture
def srv():
    made = []

    def make(**kw):
        s = Server(model_files(), **kw)
        made.append(s)
        return s
    yield make
    for s in made:
        s.close()


def test_download_full_model_with_progress_and_checksum(srv, tmp_path, monkeypatch):
    s = srv()
    monkeypatch.setenv("WEBSDR_MODEL_URL", s.template)
    pr = W.Progress()
    d = W.ensure_model("tiny", pr, root=tmp_path)
    assert W.model_ready("tiny", tmp_path) and d == tmp_path / "faster-whisper-tiny"
    assert (d / "model.bin").read_bytes() == s.files["model.bin"]
    assert not list(d.glob("*.part"))
    assert pr.total == len(s.files["model.bin"]) and pr.done == pr.total        # bytes / total are reported for the UI
    assert pr.as_dict()["state"] == "idle"
    assert W.ensure_model("tiny", pr, allow_download=False, root=tmp_path) == d  # ready: no network needed


def test_truncated_download_resumes_with_a_range_request(srv, tmp_path, monkeypatch):
    s = srv(truncate_first=True)
    monkeypatch.setenv("WEBSDR_MODEL_URL", s.template)
    pr = W.Progress()
    with pytest.raises(W.WhisperUnavailable, match="resume|interrupted|incomplete"):
        W.ensure_model("tiny", pr, root=tmp_path)
    part = tmp_path / "faster-whisper-tiny" / "model.bin.part"
    assert part.exists() and 0 < part.stat().st_size < len(s.files["model.bin"])
    assert not (tmp_path / "faster-whisper-tiny" / "model.bin").exists()         # never a half file under the final name
    assert not W.model_ready("tiny", tmp_path)
    W.ensure_model("tiny", pr, root=tmp_path)                                      # second attempt resumes
    assert (tmp_path / "faster-whisper-tiny" / "model.bin").read_bytes() == s.files["model.bin"]
    assert any(r and r.startswith("bytes=") and not r.startswith("bytes=0-") for r in s.ranges)


def test_server_without_range_support_restarts_cleanly(srv, tmp_path, monkeypatch):
    s = srv(no_range=True)
    monkeypatch.setenv("WEBSDR_MODEL_URL", s.template)
    d = tmp_path / "faster-whisper-tiny"
    d.mkdir()
    (d / "model.bin.part").write_bytes(b"garbage" * 1000)
    W.ensure_model("tiny", root=tmp_path)
    assert (d / "model.bin").read_bytes() == s.files["model.bin"]


def test_checksum_mismatch_discards_the_file(srv, tmp_path, monkeypatch):
    s = srv(bad_sha=True)
    monkeypatch.setenv("WEBSDR_MODEL_URL", s.template)
    with pytest.raises(W.WhisperUnavailable, match="checksum"):
        W.ensure_model("tiny", root=tmp_path)
    d = tmp_path / "faster-whisper-tiny"
    assert not (d / "model.bin").exists() and not (d / "model.bin.part").exists()


def test_http_error_and_unknown_model(srv, tmp_path, monkeypatch):
    s = srv()
    s.files.pop("tokenizer.json")
    monkeypatch.setenv("WEBSDR_MODEL_URL", s.template)
    pr = W.Progress()
    with pytest.raises(W.WhisperUnavailable, match="404"):
        W.ensure_model("tiny", pr, root=tmp_path)
    assert pr.state == "error"
    with pytest.raises(W.WhisperUnavailable, match="unknown model"):
        W.ensure_model("gigantic", root=tmp_path)


def test_self_repair_runs_pip_once_with_this_python_and_reports(monkeypatch):
    monkeypatch.setitem(sys.modules, "ctranslate2", None)                          # "not installed"
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        sys.modules.pop("ctranslate2", None)                                       # pip "installed" it
        return subprocess.CompletedProcess(cmd, 0, "", "")

    pr = W.Progress()
    W.ensure_deps(pr, runner=runner)
    assert len(calls) == 1 and calls[0][:4] == [sys.executable, "-m", "pip", "install"] and "ctranslate2>=4.0" in calls[0]
    assert any(a.startswith("tokenizers") for a in calls[0])
    W.ensure_deps(pr, runner=runner)                                               # present now: no second pip run
    assert len(calls) == 1


def test_self_repair_failure_is_a_message_not_a_traceback(monkeypatch):
    monkeypatch.setitem(sys.modules, "ctranslate2", None)
    pr = W.Progress()
    bad = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "ERROR: no matching distribution\nnetwork unreachable")
    with pytest.raises(W.WhisperUnavailable, match="network unreachable") as e:
        W.ensure_deps(pr, runner=bad)
    assert pr.state == "error" and "pip install" in str(e.value)

    monkeypatch.setitem(sys.modules, "ctranslate2", None)

    def boom(cmd, **kw):
        raise OSError("no pip")
    with pytest.raises(W.WhisperUnavailable, match="no pip"):
        W.ensure_deps(W.Progress(), runner=boom)
