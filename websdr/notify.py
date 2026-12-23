"""Transcribed transmissions to a Telegram channel: the audio as a voice message with the text under it.

``SttService`` tells ``TelegramNotifier.offer(row, store)`` about every change of a log row; the ones that have just been transcribed
(status ``done`` with text) go through a bounded queue to a thread that talks to the Bot API.  Off until the user gives a bot
token and a channel.  Encrypted calls have neither audio nor text in the log, so they can never get here.

The settings live in ``telegram.json`` next to the ones of the receivers, readable only by the user (it holds the token).  The token
is never sent to the browser nor written to the log.  See docs/telegram.md.
"""
from __future__ import annotations

import collections
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

log = logging.getLogger("websdr.telegram")

API = "https://api.telegram.org"
SOURCES = {"scan": "Scanner", "tetra": "TETRA", "dmr": "DMR"}
CAPTION_MAX, TEXT_MAX = 1024, 4096         # Telegram limits, in UTF-16 units
QUEUE_MAX = 50
MAX_AGE_S = 3600.0                         # an old recording transcribed again is not news
SPACING_S = 3.1                            # a bot may send about 20 messages a minute to a channel
ATTEMPTS = 5


class TelegramError(RuntimeError):
    def __init__(self, text: str, retry: float | None = None, code: int = 0) -> None:
        super().__init__(text)
        self.retry, self.code = retry, code         # retry: seconds to wait before another attempt, None = useless


def default_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "websdr" / "telegram.json"


def parse_chat(v) -> str:
    """``@channel``, ``t.me/channel`` or a numeric id (``-100...``) -> what the API wants."""
    s = str(v or "").strip()
    m = re.fullmatch(r"(?:https?://)?(?:www\.)?(?:t|telegram)\.me/([A-Za-z]\w{3,31})/?", s)
    if m:
        s = "@" + m.group(1)
    if s and not re.fullmatch(r"@[A-Za-z]\w{3,31}|-?\d{3,20}", s):
        raise ValueError("the channel must be @name, its t.me link or its numeric id (-100…); an invitation link does not work")
    return s


def u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def cut(s: str, limit: int) -> tuple[str, str]:
    """(piece of at most ``limit`` UTF-16 units, the rest), at a space when there is one near the end."""
    if u16(s) <= limit:
        return s, ""
    n, used = 0, 0
    for ch in s:
        used += u16(ch)
        if used > limit:
            break
        n += 1
    sp = s.rfind(" ", int(n * 0.7), n)
    n = sp if sp > 0 else n
    return s[:n].rstrip(), s[n:].lstrip()


def headline(row: dict) -> str:
    """What was heard, where and when."""
    x = row.get("extra") or {}
    bits = [SOURCES.get(row.get("source"), str(row.get("source") or ""))]
    if row.get("freq_hz"):
        bits.append(f"{row['freq_hz'] / 1e6:.5f}".rstrip("0").rstrip(".") + " MHz")
    if row.get("label"):
        bits.append(str(row["label"]))
    elif x.get("group") is not None:
        bits.append(f"TG {x['group']}")
    when = time.strftime("%d/%m %H:%M:%S", time.localtime(row["t_start"]))
    return "📻 " + " · ".join(b for b in bits if b) + f"\n🕒 {when} · {row.get('duration_s') or 0:.0f} s"


def to_voice(path) -> bytes | None:
    """The WAV as OGG/Opus, the only format Telegram plays as a voice message; None without a working ffmpeg."""
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-v", "error", "-nostdin", "-i", str(path), "-ac", "1", "-ar", "48000", "-c:a", "libopus", "-b:a", "24k",
                            "-application", "voip", "-f", "ogg", "-"], capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 and r.stdout[:4] == b"OggS" else None


class TelegramNotifier:
    DEFAULTS = {"enabled": False, "token": "", "chat": "", "sources": {k: True for k in SOURCES}, "keywords": "", "min_confidence": 0.0}

    def __init__(self, path: Path | str | None = None, api: str | None = None, spacing: float = SPACING_S) -> None:
        self.path = Path(path) if path else None
        self.api = (api or os.environ.get("WEBSDR_TELEGRAM_API") or API).rstrip("/")
        self.spacing = spacing
        self.cfg = json.loads(json.dumps(self.DEFAULTS))
        self._cv = threading.Condition()
        self._q: collections.deque[dict] = collections.deque()
        self._seen: collections.deque[tuple] = collections.deque(maxlen=2000)
        self._thread: threading.Thread | None = None
        self._stop = False
        self.sent = self.failed = self.dropped = 0
        self.last_error, self.last_ok = "", None
        if self.path is not None and self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self.cfg = self._checked(raw if isinstance(raw, dict) else {})
            except (OSError, ValueError, TypeError) as e:
                log.warning("cannot use %s: %s", self.path, e)

    # ---- settings
    def _checked(self, d: dict) -> dict:
        c = json.loads(json.dumps(self.cfg))
        if d.get("token"):                             # an empty one means "keep the one you have"
            t = str(d["token"]).strip()
            if not re.fullmatch(r"\d{3,20}:[A-Za-z0-9_-]{20,}", t):
                raise ValueError("that is not a bot token (@BotFather gives one like 123456789:AA…)")
            c["token"] = t
        if d.get("forget"):
            c["token"], c["enabled"] = "", False
        if "chat" in d:
            c["chat"] = parse_chat(d["chat"])
        if "sources" in d:
            c["sources"] = {k: bool((d["sources"] or {}).get(k, c["sources"][k])) for k in SOURCES}
        if "keywords" in d:
            c["keywords"] = str(d["keywords"] or "").strip()[:500]
        if "min_confidence" in d:
            c["min_confidence"] = min(1.0, max(0.0, float(d["min_confidence"] or 0)))
        if "enabled" in d and not d.get("forget"):
            c["enabled"] = bool(d["enabled"])
        if c["enabled"] and not (c["token"] and c["chat"]):
            raise ValueError("a bot token and a channel are needed first")
        return c

    def configure(self, d: dict) -> None:
        self.cfg = self._checked(d)
        self.last_error = ""
        if not self.cfg["enabled"]:
            with self._cv:
                self._q.clear()
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".telegram-")          # mkstemp: 0600 from the start
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=1)
            os.replace(tmp, self.path)
        except OSError as e:
            raise ValueError(f"cannot save the settings: {e}") from None

    def info(self) -> dict:
        """Settings and counters for the browser, without the token."""
        c = self.cfg
        return {**{k: v for k, v in c.items() if k != "token"}, "token_set": bool(c["token"]), "bot_id": c["token"].split(":")[0],
                "source_names": SOURCES, "voice": shutil.which("ffmpeg") is not None, "queued": len(self._q), "sent": self.sent,
                "failed": self.failed, "dropped": self.dropped, "last_error": self.last_error, "last_ok": self.last_ok}

    # ---- what goes in
    def wants(self, row: dict | None, now: float | None = None) -> bool:
        c = self.cfg
        if not c["enabled"] or not row or row.get("stt_status") != "done" or not (row.get("text") or "").strip():
            return False
        if (row.get("extra") or {}).get("encrypted") or not c["sources"].get(row.get("source"), False):
            return False
        if (time.time() if now is None else now) - row["t_end"] > MAX_AGE_S:
            return False
        if row.get("confidence") is not None and row["confidence"] < c["min_confidence"]:
            return False
        if c["keywords"]:
            from .apps.scanner.store import normalize
            text = normalize(row["text"])
            return any(k in text for k in (normalize(w).strip() for w in c["keywords"].split(",")) if k)
        return True

    def offer(self, row: dict | None, store) -> None:
        """Called from the transcription thread; never blocks."""
        if not self.wants(row):
            return
        key = (str(store.base), row["id"])
        with self._cv:
            if key in self._seen:
                return
            self._seen.append(key)
            if len(self._q) >= QUEUE_MAX:
                self._q.popleft()
                self.dropped += 1
            self._q.append({"row": row, "path": store.abs(row.get("path") or "")})
            self._ensure_thread()
            self._cv.notify()

    # ---- what goes out
    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop = False
            self._thread = threading.Thread(target=self._run, name="telegram", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()

    def _wait(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        with self._cv:
            while not self._stop and time.monotonic() < end:
                self._cv.wait(max(0.01, end - time.monotonic()))

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._q and not self._stop:
                    self._cv.wait()
                if self._stop:
                    return
                item = self._q.popleft()
            for k in range(ATTEMPTS):
                if self._stop or not self.cfg["enabled"]:
                    break
                try:
                    self.deliver(item)
                    self.sent += 1
                    self.last_ok, self.last_error = time.time(), ""
                    break
                except TelegramError as e:
                    self.last_error = str(e)
                    if e.retry is None or k == ATTEMPTS - 1:
                        self.failed += 1
                        log.warning("a message was not delivered: %s", e)
                        break
                    self._wait(max(e.retry, self.spacing * 2 ** k if e.code != 429 else 0))
                except Exception as e:                  # a bad recording must not stop the ones after it
                    self.failed += 1
                    self.last_error = self._clean(e)
                    log.warning("a message was not delivered: %s", self.last_error)
                    break
            self._wait(self.spacing)

    def deliver(self, item: dict) -> None:
        """One transmission.  ``item`` remembers what already went out, so a retry does not repeat it."""
        row, path = item["row"], item.get("path")
        head, text = headline(row), row["text"].strip()
        chat = {"chat_id": self.cfg["chat"]}
        if not item.get("first"):
            whole = f"{head}\n\n{text}"
            fits = u16(whole) <= CAPTION_MAX
            cap = whole if fits else head
            if path is not None and path.exists():
                voice = to_voice(path)
                sent = None
                if voice is not None:
                    try:
                        sent = self._post("sendVoice", {**chat, "caption": cap, "duration": int(round(row.get("duration_s") or 0))},
                                          ("voice", "voice.ogg", "audio/ogg", voice))
                    except TelegramError as e:
                        if e.code != 400 or "voice" not in str(e).lower():
                            raise
                if sent is None:                        # no ffmpeg, or a chat that does not admit voice messages
                    sent = self._post("sendDocument", {**chat, "caption": cap}, ("document", path.name, "audio/wav", path.read_bytes()))
                item["rest"] = "" if fits else text
            else:
                piece, item["rest"] = cut(whole, TEXT_MAX)
                sent = self._post("sendMessage", {**chat, "text": piece})
            item["first"] = sent.get("message_id") or True
        while item["rest"]:                             # a long text does not fit under the voice message: it follows as an answer
            piece, rest = cut(item["rest"], TEXT_MAX)
            extra = {"reply_parameters": json.dumps({"message_id": item["first"]})} if item["first"] is not True else {}
            self._post("sendMessage", {**chat, "text": piece, **extra})
            item["rest"] = rest

    def test(self) -> None:
        """Sends a voice message with a caption, so that both permissions are checked.  Raises ``TelegramError``."""
        if not (self.cfg["token"] and self.cfg["chat"]):
            raise TelegramError("a bot token and a channel are needed first")
        from .apps.scanner.store import WavWriter
        with tempfile.TemporaryDirectory(prefix="websdr-") as d:
            p = Path(d) / "test.wav"
            t = np.arange(16000) / 16000
            w = WavWriter(p, 16000)
            w.write((6000 * np.sin(2 * np.pi * 660 * t) * np.sin(np.pi * t) ** 2).astype("<i2"))
            w.close()
            now = time.time()
            self.deliver({"path": p, "row": {"source": "WebSDR", "freq_hz": 0, "label": "test", "t_start": now, "duration_s": 1, "extra": {},
                                             "text": "It works: the transcribed transmissions will arrive here like this one."}})
        self.last_ok, self.last_error = time.time(), ""

    def _clean(self, e) -> str:
        s = str(e) or type(e).__name__
        return s.replace(self.cfg["token"], "***")[:300] if self.cfg["token"] else s[:300]

    def _post(self, method: str, fields: dict, file: tuple | None = None) -> dict:
        b = secrets.token_hex(16)
        body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
        if file is not None:
            name, fname, ctype, data = file
            body += (f'--{b}\r\nContent-Disposition: form-data; name="{name}"; filename="{fname}"\r\nContent-Type: {ctype}\r\n\r\n').encode()
            body += data + b"\r\n"
        body += f"--{b}--\r\n".encode()
        req = urllib.request.Request(f"{self.api}/bot{self.cfg['token']}/{method}", data=body,
                                     headers={"Content-Type": f"multipart/form-data; boundary={b}"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                ans = json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                ans = json.loads(e.read())
            except ValueError:
                ans = {}
            retry = (ans.get("parameters") or {}).get("retry_after")
            text = str(ans.get("description") or f"HTTP {e.code}")
            if e.code in (401, 404):
                text = "Telegram does not accept the bot token"
            elif "chat not found" in text or e.code == 403:
                text += " (is the bot an administrator of the channel?)"
            raise TelegramError(self._clean(text), float(retry) if retry else (5.0 if e.code >= 500 else None), e.code) from None
        except (OSError, ValueError) as e:              # no network, time-out, garbage from a proxy
            raise TelegramError("cannot reach Telegram: " + self._clean(getattr(e, "reason", e)), 5.0) from None
        return ans.get("result") or {}
