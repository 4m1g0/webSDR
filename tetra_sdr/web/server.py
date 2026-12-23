"""aiohttp web backend: WebSocket audio/state streaming, HTTP API, radio worker and demo source."""
from __future__ import annotations

import asyncio
import hmac
import io
import json
import secrets
import struct
import threading
import time
import wave
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web

from ..decoder import Event
from . import live as _live

STATIC_DIR = Path(__file__).parent / "static"
SAMPLE_RATE = 8000
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
COOKIE = "tetra_token"
HUB_KEY = web.AppKey("hub")
TOKEN_KEY = web.AppKey("token", str)
WS_KEY = web.AppKey("websockets", set)


def _json_default(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(f"not JSON serialisable: {type(o)}")


def dumps(obj) -> str:
    return json.dumps(obj, default=_json_default, separators=(",", ":"))


# ------------------------------------------------------------------------------------------- auth

@web.middleware
async def auth_middleware(request: web.Request, handler):
    token = request.app[TOKEN_KEY]
    if token:
        given = request.query.get("token") or request.cookies.get(COOKIE) or ""
        if not hmac.compare_digest(given.encode(), token.encode()):
            return web.Response(status=401, text="Unauthorized: a valid ?token= is required")
    resp = await handler(request)
    if token and request.query.get("token") and request.path == "/" and isinstance(resp, web.StreamResponse):
        resp.set_cookie(COOKIE, token, httponly=True, samesite="Lax", max_age=30 * 86400)
    return resp


# ------------------------------------------------------------------------------------------- handlers

async def index(request: web.Request):
    f = STATIC_DIR / "index.html"
    if not f.exists():
        return web.Response(status=503, text="UI files are missing (tetra_sdr/web/static/index.html)")
    return web.FileResponse(f, headers={"Cache-Control": "no-cache"})


async def api_state(request: web.Request):
    hub = request.app[HUB_KEY]
    listener = hub.new_listener()
    try:
        snap = hub.snapshot(listener)
    finally:
        hub.remove_listener(listener)
    return web.Response(text=dumps(snap), content_type="application/json")


async def api_wav(request: web.Request):
    hub = request.app[HUB_KEY]
    q = request.query
    try:
        channel, start, end = q["channel"], float(q["start"]), float(q["end"])
    except (KeyError, ValueError):
        return web.Response(status=400, text="channel, start and end are required")
    buf = hub.buffer(channel)
    if buf is None:
        return web.Response(status=404, text="unknown channel")
    if hasattr(buf, "segment_audio"):
        data = buf.segment_audio(start, end)
    else:
        parts, cursor = [], start
        while cursor < end:
            pcm, new = buf.read(cursor, min(5.0, end - cursor))
            if pcm is None or new <= cursor:
                break
            parts.append(np.asarray(pcm, dtype=np.int16))
            cursor = new
        data = np.concatenate(parts) if parts else np.zeros(0, dtype=np.int16)
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(data.astype("<i2").tobytes())
    name = f"{channel}_{time.strftime('%Y%m%d-%H%M%S', time.localtime(start))}.wav"
    return web.Response(body=bio.getvalue(), content_type="audio/wav",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})


def audio_frame(gen: int, cursor: float, channel: str, pcm: np.ndarray) -> bytes:
    idb = channel.encode("ascii", "replace")
    return struct.pack("<BIdB", 1, gen, cursor, len(idb)) + idb + np.asarray(pcm, dtype="<i2").tobytes()


async def ws_handler(request: web.Request):
    hub = request.app[HUB_KEY]
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 16)
    await ws.prepare(request)
    request.app[WS_KEY].add(ws)
    listener = hub.new_listener()
    st = {"gen": listener.gen, "ev": 0, "dirty": True}

    async def send_state():
        await ws.send_str(dumps(hub.snapshot(listener)))
        st["dirty"] = False

    async def sender():
        last_state = 0.0
        while not ws.closed:
            now = hub.wall()
            chunks = listener.poll(now)
            if listener.gen != st["gen"]:
                st["gen"] = listener.gen
                await ws.send_str(dumps({"type": "flush", "gen": st["gen"]}))
                st["dirty"] = True
            for ch, cursor, pcm in chunks:
                await ws.send_bytes(audio_frame(st["gen"], cursor, ch, pcm))
            events, st["ev"] = hub.events_since(st["ev"])
            for ev in events:
                await ws.send_str(dumps(ev))
            if st["dirty"] or time.monotonic() - last_state >= 1.0:
                await send_state()
                last_state = time.monotonic()
            await asyncio.sleep(0.1)

    task = asyncio.create_task(sender())
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                handle_command(listener, json.loads(msg.data))
                st["dirty"] = True
            except (ValueError, KeyError, TypeError) as e:
                await ws.send_str(dumps({"type": "error", "message": str(e)}))
    finally:
        task.cancel()
        request.app[WS_KEY].discard(ws)
        hub.remove_listener(listener)
    return ws


def handle_command(l, m: dict) -> None:
    t = m.get("type")
    if t == "select":
        frm = m.get("from", "backlog")
        if frm not in ("backlog", "live"):
            raise ValueError("from must be backlog or live")
        l.select(str(m["channel"]), frm)
    elif t == "stop":
        l.select(None)
        l.hold = True                      # an explicit Stop is respected until the user selects a channel again
    elif t == "seek":
        l.seek(str(m["channel"]), float(m["t"]))
    elif t == "back":
        l.back(float(m["seconds"]))
    elif t == "live":
        l.live()
    elif t == "auto":
        sil = m.get("silence")
        l.set_auto(bool(m["enabled"]), float(sil) if sil is not None else None)
    elif t == "pause":
        l.set_paused(bool(m["paused"]))
    elif t == "mark_heard":
        ch = m.get("channel")
        l.mark_heard(str(ch) if ch is not None else None)
    else:
        raise ValueError(f"unknown command {t!r}")


def create_app(hub, token: str | None = None) -> web.Application:
    app = web.Application(middlewares=[auth_middleware])
    app[HUB_KEY] = hub
    app[TOKEN_KEY] = token or ""
    app[WS_KEY] = set()

    async def close_websockets(a):                 # let the server stop without waiting for browsers to leave
        for w in list(a[WS_KEY]):
            await w.close(code=1001, message=b"server shutdown")

    app.on_shutdown.append(close_websockets)
    app.router.add_get("/", index)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/api/state", api_state)
    app.router.add_get("/api/wav", api_wav)
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.router.add_static("/static", STATIC_DIR, show_index=False)
    return app


# ------------------------------------------------------------------------------------------- radio worker

def net_snapshot(dec, source: str, carrier: str) -> dict:
    s = dec.state
    return {"synced": bool(dec.synced), "mode": s.mode, "mcc": s.mcc, "mnc": s.mnc, "cc": s.colour_code,
            "la": s.location_area, "freq_hz": s.dl_frequency, "encryption": s.encryption_on_cell,
            "bursts_ok": s.bursts_ok, "bursts_bad": s.bursts_bad, "traffic_slots": s.traffic_slots,
            "freq_error_hz": float(s.freq_error_hz), "source": source, "carrier": carrier}


class RadioWorker(threading.Thread):
    """Runs the decoder over a live RTL-SDR or a recording, feeding the hub."""

    def __init__(self, hub, *, freq_hz: float | None = None, file: str | None = None, rate: float | None = None,
                 fmt: str | None = None, offset: float | None = None, gain: float | None = None, ppm: int = 0,
                 device: int = 0, speed: float = 1.0, speech=None, sdr_device=None):
        super().__init__(name="radio", daemon=True)
        self.hub, self.freq_hz, self.file, self.rate, self.fmt = hub, freq_hz, file, rate, fmt
        self.offset, self.gain, self.ppm, self.device, self.speed = offset, gain, ppm, device, speed
        self.speech = speech
        self.sdr_device = sdr_device           # a pooled HackRF / Pluto device instead of rtl_sdr (set by the websdr shell)
        self._stop_flag = threading.Event()
        self.error: str | None = None
        self.codec_error: str | None = None
        self.decoder = None

    def stop(self) -> None:
        self._stop_flag.set()

    def _prepare_codec(self) -> threading.Thread | None:
        """Build the speech codec in the background if it is missing; the radio goes on meanwhile."""
        from .. import codec
        if self.speech is not None or codec.binaries():
            return None

        def work():
            try:
                codec.setup(lambda m: self.hub.on_event(Event("info", f"voice: {m}")))
            except Exception as e:
                self.codec_error = str(e)
        t = threading.Thread(target=work, name="codec-setup", daemon=True)
        t.start()
        return t

    def run(self) -> None:
        from .. import cli, sources
        from ..decoder import Decoder
        hub = self.hub
        source = "file" if self.file else "rtl"
        carrier = f"{self.freq_hz / 1e6:.3f} MHz" if self.freq_hz else (self.file or "")
        dec = Decoder(hub.on_event)
        self.decoder = dec
        lv = None
        preparing = self._prepare_codec()
        if preparing is not None and self.file:         # a recording can wait for its voice
            while preparing.is_alive() and not self._stop_flag.is_set():
                preparing.join(0.2)

        def start_voice(t0: float = 0.0) -> None:       # signalling works without it
            nonlocal lv, preparing
            preparing = None
            try:
                lv = _live.LiveVoice(hub, self.speech, t0=t0, speed=self.speed)
                dec.voice = lv
            except Exception as e:
                hub.on_event(Event("info", f"no voice: {self.codec_error or e}"))

        if preparing is None or not preparing.is_alive():
            start_voice()
        closer = lambda: None
        try:
            if self.file:
                x, fs = sources.read_file(self.file, int(self.rate) if self.rate else None, self.fmt)
                offset = self.offset or 0.0
                if offset:
                    x = x * np.exp(-2j * np.pi * offset * np.arange(len(x)) / fs).astype(np.complex64)
                    offset = 0.0
                if fs % 72000:
                    from fractions import Fraction
                    from scipy import signal
                    fr = Fraction(72000, int(fs)).limit_denominator(100000)
                    x = signal.resample_poly(x, fr.numerator, fr.denominator).astype(np.complex64)
                    fs = 72000
                n = 262_144 - 262_144 % int(fs // 72000)
                raw = (x[i:i + n] for i in range(0, len(x), n))
            elif self.sdr_device is not None:
                src = sources.DeviceSource(self.sdr_device, self.freq_hz, int(self.rate or sources.DEFAULT_RATE), self.gain, self.ppm,
                                           sources.DEFAULT_OFFSET if self.offset is None else self.offset)
                fs, offset, raw, closer = src.rate, src.offset_hz, src.blocks(), src.close
            else:
                src = sources.RtlSdrSource(self.freq_hz, rate=int(self.rate or sources.DEFAULT_RATE), gain=self.gain,
                                           ppm=self.ppm,
                                           offset_hz=sources.DEFAULT_OFFSET if self.offset is None else self.offset,
                                           device=self.device)
                fs, offset, raw, closer = src.rate, src.offset_hz, src.blocks(), src.close
            t_origin = time.time()
            if lv:
                lv.t0 = t_origin

            def blocks():
                consumed, last_net = 0, 0.0
                for blk in raw:
                    if self._stop_flag.is_set():
                        return
                    now = time.time()
                    if preparing is not None and not preparing.is_alive():
                        start_voice(t_origin)
                    if now - last_net > 0.5:
                        hub.set_net(net_snapshot(dec, source, carrier))
                        last_net = now
                    if self.file:  # real-time pacing of recordings
                        due = t_origin + consumed / fs / self.speed
                        while time.time() < due and not self._stop_flag.is_set():
                            time.sleep(min(0.05, due - time.time()))
                    consumed += len(blk)
                    yield blk

            hub.set_net(net_snapshot(dec, source, carrier))
            cli.run_stream(blocks(), fs, offset, dec, status_every=0)
            hub.on_event(Event("info", "end of recording" if self.file else "radio stopped"))
        except Exception as e:
            self.error = str(e)
            hub.on_event(Event("info", f"radio error: {e}"))
        finally:
            closer()
            if lv:
                lv.stop()
            hub.set_net(net_snapshot(dec, source, carrier))


# ------------------------------------------------------------------------------------------- demo source

_TS_MASK = {1: 8, 2: 4, 3: 2, 4: 1}


def synth_speech(duration: float, f0: float, seed: int, formants=((700, 90), (1200, 110), (2600, 160))) -> np.ndarray:
    """Speech-like buzz: glottal pulse train through formant resonators, syllable envelope, vibrato."""
    from scipy import signal
    rng = np.random.default_rng(seed)
    n = int(duration * SAMPLE_RATE)
    t = np.arange(n) / SAMPLE_RATE
    f = f0 * (1 + 0.04 * np.sin(2 * np.pi * 4.5 * t) + 0.03 * np.sin(2 * np.pi * 0.7 * t))
    phase = np.cumsum(f) / SAMPLE_RATE
    src = (phase % 1.0) * 2 - 1                      # sawtooth glottal source
    out = np.zeros(n)
    seg = max(1, int(0.18 * SAMPLE_RATE))            # a new "vowel" every ~180 ms
    for i in range(0, n, seg):
        shift = rng.uniform(0.75, 1.3)
        y = src[i:i + seg + 400].copy()
        for fc, bw in formants:
            fc2 = min(fc * shift, 3500)
            r = np.exp(-np.pi * bw / SAMPLE_RATE)
            th = 2 * np.pi * fc2 / SAMPLE_RATE
            y = signal.lfilter([1 - r], [1, -2 * r * np.cos(th), r * r], y)
        m = min(len(y), n - i)
        out[i:i + m] += y[:m] * np.hanning(len(y))[:m] if len(y) > 1 else 0
    syl = 0.5 + 0.5 * np.sin(2 * np.pi * rng.uniform(3.0, 4.5) * t + rng.uniform(0, 6))
    pauses = (np.sin(2 * np.pi * 0.35 * t + rng.uniform(0, 6)) > -0.7).astype(float)
    pauses = np.convolve(pauses, np.ones(400) / 400, mode="same")
    out = out * syl * pauses
    out *= 9000 / max(np.abs(out).max(), 1e-9)
    fade = np.minimum(1.0, np.minimum(np.arange(n), np.arange(n)[::-1]) / 400)
    return (out * fade).astype(np.int16)


class DemoSource(threading.Thread):
    """Fake overlapping calls on TS2/TS3 so the UI can be explored without a radio."""

    # (tn, group, talker, start offset s, duration s, encrypted, f0)
    SCENARIO = [
        (2, 1001, 88491, 1.0, 7.0, False, 130.0),
        (3, 2002, 88386, 4.0, 8.0, False, 210.0),
        (2, 1001, 88633, 14.0, 5.0, False, 170.0),
        (3, 2002, 88491, 21.0, 6.0, False, 125.0),
        (2, 3003, 90100, 29.0, 4.0, True, 150.0),
        (3, 1001, 88633, 31.0, 7.0, False, 190.0),
    ]
    PERIOD = 45.0

    def __init__(self, hub, speed: float = 1.0):
        super().__init__(name="demo", daemon=True)
        self.hub, self.speed = hub, speed
        self._stop_flag = threading.Event()
        self._call_id = 100

    def stop(self) -> None:
        self._stop_flag.set()

    def _net(self, ok=0):
        self.hub.set_net({"synced": True, "mode": "TMO", "mcc": 214, "mnc": 9, "cc": 17, "la": 4242,
                          "freq_hz": 392_500_000, "encryption": False, "bursts_ok": ok, "bursts_bad": 3,
                          "traffic_slots": ok // 4, "freq_error_hz": 874.0, "source": "demo",
                          "carrier": "392.500 MHz (demo)"})

    def _event(self, kind, text, **data):
        self.hub.on_event(Event(kind, text, data))

    def run(self) -> None:
        hub = self.hub
        self._event("sync", "TMO sync  MCC=214 MNC=9 CC=17  TN=1 FN=18 MN=1  freq error +874 Hz (demo)",
                    mode="TMO", mcc=214, mnc=9, colour_code=17)
        self._event("sysinfo", "SYSINFO  DL 400.0000 MHz  LA=4242  encryption=off  voice=yes (demo)",
                    mac_pdu="MAC-BROADCAST", broadcast_type=0)
        cycle = 0
        ok = 0
        while not self._stop_flag.is_set():
            base = time.time()
            plan = [dict(tn=tn, group=g, talker=tk, start=base + s / self.speed, dur=d, enc=enc,
                         audio=None if enc else synth_speech(d, f0, seed=cycle * 10 + i),
                         call_id=self._next_id(), sid=f"demo-{cycle}-{i}", sent=0, state=0)
                    for i, (tn, g, tk, s, d, enc, f0) in enumerate(self.SCENARIO)]
            sds_at = base + 16.0 / self.speed
            sds_done = False
            end = base + self.PERIOD / self.speed
            while time.time() < end and not self._stop_flag.is_set():
                now = time.time()
                ok += 12
                for c in plan:
                    el = (now - c["start"]) * self.speed
                    if el < 0 or c["state"] == 2:
                        continue
                    if c["state"] == 0:
                        c["state"] = 1
                        self._event("call", f"D-SETUP  call={c['call_id']}  group/dest={c['group']}  "
                                            f"from={c['talker']}  point-to-multipoint (group)  simplex  "
                                            f"{'ENCRYPTED' if c['enc'] else 'clear'}",
                                    cmce="D-SETUP", call_id=c["call_id"], ssi=c["group"],
                                    calling_party_ssi=c["talker"], encryption_flag=int(c["enc"]),
                                    timeslot_assigned=_TS_MASK[c["tn"]], communication_type=1, simplex_duplex=0,
                                    mac_pdu="MAC-RESOURCE")
                        self._event("call", f"D-TX-GRANTED  call={c['call_id']}  talker={c['talker']}",
                                    cmce="D-TX-GRANTED", call_id=c["call_id"], transmitting_party_ssi=c["talker"])
                    done = el >= c["dur"]
                    upto = c["dur"] if done else el
                    n_new = int(upto * SAMPLE_RATE) - c["sent"]
                    if n_new >= SAMPLE_RATE * 0.25 or (done and n_new > 0):
                        if c["enc"]:
                            hub.publish_audio(c["tn"], c["sid"], c["start"], None, duration=upto, ok=False,
                                              final=done)
                        else:
                            pcm = c["audio"][c["sent"]:c["sent"] + n_new]
                            hub.publish_audio(c["tn"], c["sid"], c["start"], pcm, ok=True, final=done)
                        c["sent"] += n_new
                    if done:
                        c["state"] = 2
                        self._event("call", f"D-RELEASE  call={c['call_id']}  cause=0", cmce="D-RELEASE",
                                    call_id=c["call_id"], disconnect_cause=0)
                if not sds_done and now >= sds_at:
                    sds_done = True
                    self._event("sds", 'SDS  88491 -> 1001  "Llegando en 5 minutos"', cmce="D-SDS-DATA",
                                calling_party_ssi=88491, ssi=1001, sds_text="Llegando en 5 minutos")
                self._net(ok)
                time.sleep(0.1)
            cycle += 1

    def _next_id(self) -> int:
        self._call_id += 1
        return self._call_id


# ------------------------------------------------------------------------------------------- entry point

def prepare_binding(host: str, token: str | None) -> str | None:
    if host not in LOOPBACK and not token:
        token = secrets.token_urlsafe(12)
        print(f"Binding to {host} without --token: a random token was generated for this run.", flush=True)
    return token


def run_web(hub, host: str, port: int, token: str | None, worker=None) -> None:
    token = prepare_binding(host, token)
    app = create_app(hub, token)

    async def on_start(app):
        if worker:
            worker.start()

    async def on_cleanup(app):
        if worker:
            worker.stop()
            worker.join(timeout=5)

    app.on_startup.append(on_start)
    app.on_cleanup.append(on_cleanup)
    shown = "localhost" if host in ("0.0.0.0", "::") else host
    url = f"http://{shown}:{port}/" + (f"?token={token}" if token else "")
    print(f"tetra-sdr web interface: {url}", flush=True)
    if host in ("0.0.0.0", "::"):
        print("Listening on all interfaces: replace 'localhost' with this machine's address from the other computer.",
              flush=True)
    web.run_app(app, host=host, port=port, print=None)


def main_web(a) -> int:
    from .hub import Hub
    from .. import cli

    if a.demo:
        carrier, worker = "demo", None
    elif a.file or a.freq:
        carrier = f"{cli.parse_freq(a.freq) / 1e6:.3f} MHz" if a.freq else a.file
        worker = None
    else:
        print("error: give -f FREQ, --file RECORDING or --demo")
        return 2
    hub = Hub(carrier=carrier, retention=a.retention_min * 60.0)
    if a.demo:
        worker = DemoSource(hub, speed=a.speed)
    else:
        worker = RadioWorker(hub, freq_hz=cli.parse_freq(a.freq) if a.freq else None, file=a.file, rate=a.rate,
                             fmt=a.format, offset=a.offset, gain=a.gain, ppm=a.ppm, device=a.device, speed=a.speed)
    run_web(hub, a.host, a.port, a.token, worker)
    return 0
