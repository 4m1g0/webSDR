"""Telegram delivery against a local imitation of the Bot API."""
import asyncio
import json
import shutil
import stat
import threading
import time
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest

from websdr import notify
from websdr.apps.scanner.store import LogStore, WavWriter
from websdr.notify import TelegramError, TelegramNotifier, cut, parse_chat, u16

TOKEN = "123456789:" + "A" * 35


class Bot:
    """Records the calls; ``script`` holds (status, answer) for the next ones."""

    def __init__(self):
        bot = self
        self.calls, self.script = [], []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                msg = BytesParser().parsebytes(b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw)
                f = {p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in msg.get_payload()}
                bot.calls.append((self.path, {k: v if k in ("voice", "document") else v.decode() for k, v in f.items()}))
                code, ans = bot.script.pop(0) if bot.script else (200, {"ok": True, "result": {"message_id": 100 + len(bot.calls)}})
                self.send_response(code); self.end_headers(); self.wfile.write(json.dumps(ans).encode())

            def log_message(self, *a): pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def wait(self, n, t=8.0):
        end = time.time() + t
        while len(self.calls) < n and time.time() < end:
            time.sleep(0.02)
        assert len(self.calls) >= n, self.calls


@pytest.fixture
def bot():
    b = Bot()
    yield b
    b.srv.shutdown(); b.srv.server_close()


@pytest.fixture
def store(tmp_path):
    s = LogStore(tmp_path / "log")
    yield s
    s.close()


def speech(rate):
    from tetra_sdr.web.server import synth_speech
    return np.asarray(synth_speech(2.0, 120.0, 1)).astype("<i2")


def add(store, text="Hola, prueba", source="scan", status="done", age=5.0, **extra):
    p = store.new_path(time.time() - age, 446.00625e6, "nfm")
    w = WavWriter(p, 16000); w.write((3000 * np.sin(np.arange(32000) * 0.2)).astype("<i2")); w.close()
    now = time.time() - age
    r = store.add(t_start=now - 2, t_end=now, freq_hz=446006250, mode="nfm", label="PMR 1", source=source, duration_s=2.0, rate=16000,
                  path=store.rel(p), bytes=1, stt_status="pending", extra=extra)
    return store.update_stt(r["id"], text=text, confidence=0.8, status=status)


def make(bot, **cfg):
    n = TelegramNotifier(None, api=bot.url, spacing=0.02)
    n.configure({"token": TOKEN, "chat": "@my_channel", "enabled": True, **cfg})
    return n


def test_voice_and_text_reach_the_channel_once(bot, store):
    n = make(bot)
    row = add(store)
    n.offer(row, store); n.offer(row, store)                         # the log tells about every change of a row
    bot.wait(1)
    n.offer(add(store, "segunda"), store)
    bot.wait(2); time.sleep(0.1)
    assert len(bot.calls) == 2
    path, f = bot.calls[0]
    assert path == f"/bot{TOKEN}/" + ("sendVoice" if shutil.which("ffmpeg") else "sendDocument")
    assert f["chat_id"] == "@my_channel" and f["caption"].endswith("\n\nHola, prueba") and "446.00625 MHz · PMR 1" in f["caption"]
    if shutil.which("ffmpeg"):
        assert f["voice"][:4] == b"OggS" and b"OpusHead" in f["voice"][:100]
    assert n.sent == 2 and not n.last_error


def test_only_what_was_asked_for(bot, store):
    n = make(bot, sources={"tetra": False}, keywords="Incendio, S.O.S", min_confidence=0.5)
    ok = add(store, "Hay un INCENDIO en el monte")
    assert n.wants(ok)
    assert not n.wants(add(store, "todo tranquilo"))
    assert not n.wants(add(store, "incendio", source="tetra")) and n.wants(add(store, "incendio", source="dmr"))
    assert not n.wants(add(store, "incendio", status="filtered")) and not n.wants(add(store, "incendio", age=7200))
    assert not n.wants(add(store, "incendio", source="dmr", encrypted=True)) and not n.wants({**ok, "confidence": 0.2})
    n.configure({"enabled": False})
    assert not n.wants(ok) and not n.wants(None)


def test_without_ffmpeg_the_wav_goes_as_a_file(bot, store, monkeypatch):
    monkeypatch.setattr(notify.shutil, "which", lambda _: None)
    n = make(bot)
    n.offer(add(store), store)
    bot.wait(1)
    assert bot.calls[0][0].endswith("sendDocument") and bot.calls[0][1]["document"][:4] == b"RIFF"


def test_long_text_follows_the_voice_and_a_retry_does_not_repeat_it(bot, store):
    n = make(bot)
    text = " ".join(f"palabra{i} 🚒" for i in range(500))
    bot.script = [(200, {"ok": True, "result": {"message_id": 7}}), (429, {"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 1}})]
    t0 = time.time()
    n.offer(add(store, text), store)
    bot.wait(4)
    assert time.time() - t0 >= 1.0                                   # waited what Telegram asked for
    kinds = [c[0].rsplit("/", 1)[1] for c in bot.calls]
    assert kinds.count("sendMessage") == 3 and len(kinds) == 4         # refused, again, second piece; the audio only once
    assert json.loads(bot.calls[2][1]["reply_parameters"]) == {"message_id": 7}
    assert bot.calls[1][1]["text"] == bot.calls[2][1]["text"] and bot.calls[2][1]["text"] + " " + bot.calls[3][1]["text"] == text
    assert all(u16(c[1].get("text", "")) <= 4096 for c in bot.calls)


def test_errors_are_clear_and_never_show_the_token(bot, store):
    n = make(bot)
    bot.script = [(401, {"ok": False, "description": "Unauthorized"})]
    with pytest.raises(TelegramError, match="bot token"):
        n.test()
    bot.script = [(403, {"ok": False, "description": f"Forbidden: bot is not a member {TOKEN}"})]
    n.offer(add(store), store)
    bot.wait(2); time.sleep(0.1)
    assert n.failed == 1 and "administrator" in n.last_error and TOKEN not in n.last_error and "A" * 35 not in json.dumps(n.info())
    n.api = "http://127.0.0.1:1"
    with pytest.raises(TelegramError, match="cannot reach"):
        n.test()


def test_settings_file_is_private_and_checked(tmp_path, bot):
    p = tmp_path / "c" / "telegram.json"
    n = TelegramNotifier(p, api=bot.url)
    for bad in ({"enabled": True}, {"token": "abc"}, {"chat": "https://t.me/+AbCdEf"}, {"min_confidence": "x"}):
        with pytest.raises(ValueError):
            n.configure(bad)
    n.configure({"token": TOKEN, "chat": "https://t.me/my_channel", "enabled": True})
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    n.configure({"token": "", "keywords": "x"})                       # an empty token keeps the stored one
    m = TelegramNotifier(p)
    assert m.cfg["token"] == TOKEN and m.cfg["chat"] == "@my_channel" and m.cfg["enabled"] and m.info()["bot_id"] == "123456789"
    m.configure({"forget": True})
    assert not m.cfg["enabled"] and TOKEN not in p.read_text()
    assert parse_chat("-1001234567890") == "-1001234567890" and cut("a" * 10, 4) == ("aaaa", "aaaaaa")


def test_api_of_the_shell_and_the_way_from_the_transcription(tmp_path, bot):
    from aiohttp.test_utils import TestClient, TestServer
    from websdr.apps.scanner.app import ScannerApp
    from websdr.apps.scanner.stt import FakeTranscriber, Job
    from websdr.device import DeviceManager
    from websdr.server import create_shell

    async def go():
        m = DeviceManager.demo(1)
        app = ScannerApp(m, demo=True, base_dir=tmp_path / "scan") if "base_dir" in ScannerApp.__init__.__code__.co_varnames else ScannerApp(m, demo=True)
        n = TelegramNotifier(tmp_path / "t.json", api=bot.url, spacing=0.02)
        async with TestClient(TestServer(create_shell([app], m, notifier=n))) as c:
            r = await c.post("/api/telegram", json={"token": TOKEN, "chat": "@my_channel", "enabled": True}, headers={"Origin": "https://evil.example"})
            assert r.status == 403 and not n.cfg["token"]
            r = await c.post("/api/telegram", json={"enabled": True})
            assert r.status == 400
            r = await c.post("/api/telegram", json={"token": TOKEN, "chat": "@my_channel", "enabled": True})
            assert r.status == 200 and TOKEN not in await r.text() and TOKEN not in await (await c.get("/api/telegram")).text()
            r = await c.post("/api/telegram/test")
            assert r.status == 200 and "It works" in bot.calls[0][1]["caption"]
            stt = app._ensure_stt()
            row = add(app.store, "", status="pending")
            w = WavWriter(app.store.abs(row["path"]), 8000); w.write(speech(8000)); w.close()
            stt.submit(Job(row["id"], str(app.store.abs(row["path"])), 16000, 2.0, None, True))
            await asyncio.get_running_loop().run_in_executor(None, bot.wait, 2)
            assert app.store.get(row["id"])["text"] in bot.calls[1][1]["caption"]
    asyncio.run(asyncio.wait_for(go(), 40))
