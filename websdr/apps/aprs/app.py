"""APRS app: one shared capture, one NFM channel + AFSK 1200 modem, many viewers.

Protocol on ``GET /ws`` (docs/lora-rds-spec.md, section 4.3).

Server -> client JSON
  ``state``    {hardware:{center_hz,sample_rate,gain,ppm,kind,name}, channel:{freq_hz,bw,afc,out_of_span},
               home:{lat,lon}|null, stats:{level_db,noise_db,audio_db,carrier,afc_hz,packets_per_min,decoded,failed,
               by_variant:{A:n,..}}, clients, error}
  ``packet``   {id, t (epoch s), raw (TNC-2 text), src, dst, path:[{call,h}], variant, ptype, aprs:{parsed fields}}
  ``stations`` {stations:[...]}  (all stations, ~1/s when something changed; ``track`` = last 40 points [t,lat,lon])
  ``history``  {packets:[last 200], stations:[...], messages:[...]}  (once, right after connecting)
  ``cleared``, ``error`` {message}
Binary (first byte = type)
  ``'A'`` audio: [u8 'A'][u32 LE rate][u8 channels][int16 LE PCM], 48 kHz mono, 50 ms frames, like the FM app (only after
          ``{"type":"audio","enabled":true}``)
  ``'S'`` audio spectrum: [u8 'S'][f32 LE max_hz][u16 LE nbins][nbins x u8], bins 0..max_hz (4 kHz) of the demodulated audio,
          dB = -130 + v*0.5 (re full scale), ~20 lines/s: the 1200 / 2200 Hz tones of the modem are visible.
Client -> server JSON
  ``hardware`` {center_hz?, sample_rate?, gain?, ppm?}, ``channel`` {freq_hz?, bw?, afc?}, ``home`` {lat, lon} (null = none),
  ``audio`` {enabled}, ``clear``.
HTTP: ``/api/status``, ``/api/stations.json``, ``/api/stations.kml``, ``/api/packets.json`` (``?format=csv``),
``/api/messages.json``.
"""
from __future__ import annotations

import asyncio
import collections
import csv
import io
import json
import logging
import struct
import threading
import time
from pathlib import Path
from xml.sax.saxutils import escape

import numpy as np
from aiohttp import WSMsgType, web

from ... import rates
from ...device import DeviceError, TuningRefused
from ..base import SdrApp
from ..fm.dsp import AUDIO_RATE
from .ax25 import parse_frame, tnc2
from .chain import DEFAULT_BW, AprsChain
from .parser import parse_aprs
from .stations import StationDB

log = logging.getLogger("websdr.aprs")

STATIC_DIR = Path(__file__).parent / "static"
SAMPLE_RATES = (1024000, 1920000, 2400000)
DEFAULT_FREQ = 144.800e6
BLOCKS_PER_SEC = 20
IDLE_SECONDS = 60.0
STATE_PERIOD = 0.25
STATIONS_PERIOD = 1.0
USABLE_SPAN = 0.45
FRAME_SAMPLES = AUDIO_RATE // 20
AUDIO_BACKLOG = 40
SPEC_N = 2048
SPEC_MAX_HZ = 4000.0
MAX_PACKETS = 1000
MAX_MESSAGES = 500
MIN_FREQ, MAX_FREQ = 1e6, 2.2e9
_AUDIO_HDR = struct.Struct("<BIB")
_SPEC_HDR = struct.Struct("<BfH")


class Client:
    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws = ws
        self.audio = False
        self.ctl: collections.deque = collections.deque()
        self.frames: collections.deque = collections.deque(maxlen=AUDIO_BACKLOG)
        self.spec: bytes | None = None
        self.wake = asyncio.Event()
        self.last_state = 0.0
        self.task: asyncio.Task | None = None


class AprsApp(SdrApp):
    id = "aprs"
    title = "APRS"
    icon = "📍"
    description = "Decodes APRS (AFSK 1200, AX.25) with map, stations and messages"

    def __init__(self, manager, **opts) -> None:
        super().__init__(manager, **opts)
        self.hw = {"center_hz": DEFAULT_FREQ + 0.25 * 1024000, "sample_rate": 1024000, "gain": None, "ppm": 0}
        self.ch = {"freq_hz": DEFAULT_FREQ, "bw": DEFAULT_BW, "afc": True}
        self.clients: set[Client] = set()
        self.device = None
        self.error: str | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._hw_lock = threading.Lock()
        self._dsp_lock = threading.RLock()
        self._act_lock: asyncio.Lock | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._running = False
        self._chain: AprsChain | None = None
        self._out_of_span = False
        self._want_audio = False
        self._carry = np.zeros(0, np.float32)
        self._abuf = np.zeros(SPEC_N, np.float32)
        self._win = np.hanning(SPEC_N).astype(np.float32)
        self._stats: dict = {}
        self.db = StationDB()
        self.packets: collections.deque = collections.deque(maxlen=MAX_PACKETS)
        self.messages: collections.deque = collections.deque(maxlen=MAX_MESSAGES)
        self._times: collections.deque = collections.deque()          # epoch of decoded packets (last minute)
        self._next_id = 1
        self._failed = 0
        self._decoded = 0
        self._last_stations = 0.0

    # ------------------------------------------------------------ lifecycle
    async def activate(self, center_hz=None, sample_rate=None, gain=..., ppm=None, **_ignored) -> None:
        self._loop = asyncio.get_running_loop()
        if self._act_lock is None:
            self._act_lock = asyncio.Lock()
        async with self._act_lock:
            self._cancel_idle()
            if self._running:
                return
            if center_hz:
                self.hw["center_hz"] = float(center_hz)
            if sample_rate:
                if int(sample_rate) not in rates.under(SAMPLE_RATES):
                    raise ValueError(f"sample_rate must be one of {rates.under(SAMPLE_RATES)}")
                self.hw["sample_rate"] = int(sample_rate)
            if gain is not ...:
                self.hw["gain"] = gain
            if ppm is not None:
                self.hw["ppm"] = int(ppm)
            await self.manager.acquire(self, freq_hz=self.hw["center_hz"])
            dev = self.manager.new_device()
            hw = self.hw
            try:
                await self._loop.run_in_executor(
                    None, lambda: dev.open(hw["center_hz"], hw["sample_rate"], hw["gain"], hw["ppm"]))
            except Exception as e:
                self.error = str(e) or type(e).__name__
                try:
                    dev.close()
                finally:
                    await self.manager.release(self)
                raise DeviceError(self.error) from e
            self.error = None
            self.device = dev
            self._rebuild()
            self._stop = threading.Event()
            self._running = True
            self._thread = threading.Thread(target=self._reader, args=(dev, self._stop), name="aprs-reader", daemon=True)
            self._thread.start()
        self._broadcast_state()

    async def deactivate(self) -> None:
        self._cancel_idle()
        if not self._running and self._thread is None and self.device is None:
            return
        self._running = False
        self._stop.set()
        dev, thread = self.device, self._thread
        self.device = self._thread = None
        loop = asyncio.get_running_loop()
        if dev is not None:
            await loop.run_in_executor(None, dev.close)
        if thread is not None:
            await loop.run_in_executor(None, lambda: thread.join(timeout=3))
        await self.manager.release(self)
        if self.clients and not self.error:
            self.error = "The dongle is being used by another application"
        self._broadcast_state()

    def share_need(self, slot):
        return self.hw["center_hz"], self.hw["sample_rate"], 2 * abs(self.ch["freq_hz"] - self.hw["center_hz"]) + 60e3

    def status(self) -> dict:
        return {"running": self._running, "clients": len(self.clients), "error": self.error,
                "center_hz": self.hw["center_hz"], "sample_rate": self.hw["sample_rate"],
                "channel": dict(self.ch), "stations": len(self.db.stations), "packets": len(self.packets)}

    def demo_install(self, device) -> None:
        from .synth import AprsDemo
        demo = AprsDemo()
        device.extra_signals.append(lambda center, fs, idx: demo.render(center, fs, idx))

    def _cancel_idle(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    def _schedule_idle(self) -> None:
        self._cancel_idle()
        if self._loop is not None and self._running:
            self._idle = self._loop.call_later(IDLE_SECONDS, lambda: asyncio.ensure_future(self._idle_stop()))

    async def _idle_stop(self) -> None:
        self._idle = None
        if not self.clients:
            self.error = None
            await self.deactivate()

    # ------------------------------------------------------------ analysis chain
    def _rebuild(self) -> None:
        with self._dsp_lock:
            fs, center, ch = self.hw["sample_rate"], self.hw["center_hz"], self.ch
            off = ch["freq_hz"] - center
            self._out_of_span = abs(off) + ch["bw"] / 2 > fs / 2 * 0.97
            self._carry = np.zeros(0, np.float32)
            if self._out_of_span:
                self._chain = None
                return
            self._chain = AprsChain(fs, off, ch["bw"], afc=ch["afc"])

    # ------------------------------------------------------------ reader thread
    def _reader(self, dev, stop: threading.Event) -> None:
        loop = self._loop
        try:
            while not stop.is_set():
                fs = int(self.hw["sample_rate"])
                iq = dev.read(max(1024, fs // BLOCKS_PER_SEC))
                if stop.is_set():
                    break
                with self._dsp_lock:
                    chain = self._chain
                    if chain is None:
                        loop.call_soon_threadsafe(self._deliver, None, [], [], {}, 0)
                        continue
                    audio, frames = chain.process(iq)
                    stats = {"level_db": round(float(chain.level_db), 1),
                             "noise_db": None if chain.noise_db is None else round(float(chain.noise_db), 1),
                             "audio_db": round(float(chain.audio_db), 1), "carrier": bool(chain.carrier),
                             "afc_hz": round(chain.afc_hz), "bad_fcs": int(chain.stats["bad_fcs"]),
                             "by_variant": dict(chain.stats["by_variant"])}
                pkts, bad = [], 0
                for f in frames:
                    p = self._packet(f)
                    if p is None:
                        bad += 1
                    else:
                        pkts.append(p)
                spec = self._spectrum(audio)
                aframes = self._audio_frames(audio) if self._want_audio else []
                loop.call_soon_threadsafe(self._deliver, spec, aframes, pkts, stats, bad)
        except Exception as e:                       # device died, or closed under us
            if not stop.is_set():
                log.warning("aprs reader stopped: %s", e, exc_info=True)
                loop.call_soon_threadsafe(self._on_reader_error, dev, str(e) or type(e).__name__)

    @staticmethod
    def _packet(f: dict) -> dict | None:
        fr = parse_frame(f["frame"])
        if fr is None or not fr["ui"]:
            return None
        try:
            parsed = parse_aprs(fr)
        except Exception as e:                       # a malformed packet must never stop the receiver
            log.debug("parse failed: %s", e)
            parsed = {"type": "unknown"}
        return {"raw": tnc2(fr), "src": fr["src"], "dst": fr["dst"], "path": fr["path"], "variant": f["variant"],
                "ptype": parsed.get("type", "unknown"), "aprs": parsed}

    def _spectrum(self, audio: np.ndarray) -> bytes | None:
        if len(audio) == 0:
            return None
        n = min(len(audio), SPEC_N)
        self._abuf = np.concatenate((self._abuf[n:], audio[-n:].astype(np.float32)))
        sp = np.fft.rfft(self._abuf * self._win)
        p = (sp.real ** 2 + sp.imag ** 2) / (self._win.sum() / 2.0) ** 2
        nb = int(SPEC_MAX_HZ / (AUDIO_RATE / SPEC_N))
        db = 10.0 * np.log10(p[:nb] + 1e-13)
        u8 = np.clip((db + 130.0) / 0.5, 0, 255).astype(np.uint8)
        return _SPEC_HDR.pack(ord("S"), SPEC_MAX_HZ, nb) + u8.tobytes()

    def _audio_frames(self, audio: np.ndarray) -> list[bytes]:
        buf = np.concatenate((self._carry, audio))
        n = len(buf) // FRAME_SAMPLES * FRAME_SAMPLES
        hdr = _AUDIO_HDR.pack(ord("A"), AUDIO_RATE, 1)
        out = [hdr + np.clip(buf[i:i + FRAME_SAMPLES] * 32767.0, -32768, 32767).astype("<i2").tobytes()
               for i in range(0, n, FRAME_SAMPLES)]
        self._carry = buf[n:]
        return out

    # ------------------------------------------------------------ event-loop side
    def _deliver(self, spec, aframes, pkts, stats, bad) -> None:
        now = time.monotonic()
        wall = time.time()
        if stats:
            self._stats = stats
        self._failed += bad
        msgs = []
        for p in pkts:
            p["id"] = self._next_id
            self._next_id += 1
            p["t"] = round(wall, 2)
            self._decoded += 1
            self._times.append(wall)
            self.packets.append(p)
            self.db.update(p, wall)
            m = self._message_of(p, wall)
            if m:
                self.messages.append(m)
            msgs.append(json.dumps({"type": "packet", **p}))
        while self._times and wall - self._times[0] > 60.0:
            self._times.popleft()
        send_stations = self.db.changed and now - self._last_stations >= STATIONS_PERIOD
        if send_stations:
            self._last_stations = now
            self.db.changed = False
            st_json = json.dumps({"type": "stations", "stations": self.db.listing()})
        for c in list(self.clients):
            if spec is not None:
                c.spec = spec
            if c.audio:
                c.frames.extend(aframes)
            c.ctl.extend(msgs)
            if send_stations:
                c.ctl.append(st_json)
            if now - c.last_state >= STATE_PERIOD:
                c.last_state = now
                c.ctl.append(self._state_json())
            c.wake.set()

    @staticmethod
    def _message_of(p: dict, t: float) -> dict | None:
        m = p["aprs"].get("message")
        if p["ptype"] != "message" or not m:
            return None
        return {"id": p["id"], "t": t, "from": p["src"], "to": m["to"], "kind": m["kind"], "text": m.get("text"),
                "msgno": m.get("id")}

    def _on_reader_error(self, dev, msg: str) -> None:
        if self.device is not dev:
            return
        self.error = msg
        self._running = False
        self._stop.set()
        self.device = None
        self._thread = None

        async def cleanup():
            try:
                await asyncio.get_running_loop().run_in_executor(None, dev.close)
            finally:
                await self.manager.release(self)
        asyncio.ensure_future(cleanup())
        self._broadcast_state()

    def _state(self) -> dict:
        hw, ch, dev = self.hw, self.ch, self.device
        st = dict(self._stats) if self._stats else {}
        st["decoded"] = self._decoded
        st["failed"] = self._failed + int(st.pop("bad_fcs", 0))
        st["packets_per_min"] = len(self._times)
        home = self.db.home
        return {"type": "state",
                "hardware": {"rates": rates.under(SAMPLE_RATES), "center_hz": hw["center_hz"], "sample_rate": hw["sample_rate"], "gain": hw["gain"],
                             "ppm": hw["ppm"], "kind": getattr(dev, "kind", None) or "none",
                             "name": getattr(dev, "name", None) or ""},
                "channel": {"freq_hz": ch["freq_hz"], "bw": ch["bw"], "afc": ch["afc"], "out_of_span": self._out_of_span},
                "home": None if home is None else {"lat": home[0], "lon": home[1]},
                "stats": st, "clients": len(self.clients), "error": self.error}

    def _state_json(self) -> str:
        return json.dumps(self._state())

    def _broadcast_state(self) -> None:
        txt = self._state_json()
        for c in list(self.clients):
            c.ctl.append(txt)
            c.wake.set()

    # ------------------------------------------------------------ hardware / channel
    def _apply_hw(self, msg: dict) -> None:
        with self._hw_lock:
            dev, hw = self.device, self.hw
            if msg.get("sample_rate") is not None:
                rate = int(msg["sample_rate"])
                if rate not in rates.under(SAMPLE_RATES):
                    raise ValueError(f"sample_rate must be one of {rates.under(SAMPLE_RATES)}")
                if rate != hw["sample_rate"]:
                    if dev is not None:
                        dev.set_sample_rate(rate)
                    hw["sample_rate"] = rate
            if msg.get("center_hz") is not None:
                f = float(msg["center_hz"])
                if not MIN_FREQ <= f <= MAX_FREQ:
                    raise ValueError("center_hz out of range")
                if dev is not None:
                    dev.retune(f)
                hw["center_hz"] = f
            if "gain" in msg:
                g = None if msg["gain"] is None else float(msg["gain"])
                if dev is not None:
                    dev.set_gain(g)
                hw["gain"] = g
            if msg.get("ppm") is not None:
                p = int(msg["ppm"])
                if dev is not None:
                    dev.set_ppm(p)
                hw["ppm"] = p
            self._rebuild()

    async def _hardware(self, msg: dict) -> None:
        await asyncio.get_running_loop().run_in_executor(None, self._apply_hw, msg)
        self._broadcast_state()

    async def _channel(self, msg: dict) -> None:
        ch = self.ch
        f = float(msg["freq_hz"]) if msg.get("freq_hz") is not None else ch["freq_hz"]
        bw = float(msg["bw"]) if msg.get("bw") is not None else ch["bw"]
        if not MIN_FREQ <= f <= MAX_FREQ:
            raise ValueError("freq_hz out of range")
        if not 6000.0 <= bw <= 40000.0:
            raise ValueError("bw must be 6000..40000 Hz")
        old = dict(ch)
        ch["freq_hz"], ch["bw"] = f, bw
        if "afc" in msg:
            ch["afc"] = bool(msg["afc"])
        fs, center = self.hw["sample_rate"], self.hw["center_hz"]
        if abs(f - center) > USABLE_SPAN * fs - bw / 2:
            try:
                await self._hardware({"center_hz": f + 0.25 * fs})
            except TuningRefused:                    # shared receiver: go on with the channel we had
                ch.update(old)
                with self._dsp_lock:
                    self._rebuild()
                self._broadcast_state()
                raise
        else:
            with self._dsp_lock:
                self._rebuild()
            self._broadcast_state()

    # ------------------------------------------------------------ http / ws
    def subapp(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._index)
        app.router.add_get("/ws", self._ws)
        app.router.add_get("/api/status", self._api_status)
        app.router.add_get("/api/stations.json", self._api_stations)
        app.router.add_get("/api/stations.kml", self._api_kml)
        app.router.add_get("/api/packets.json", self._api_packets)
        app.router.add_get("/api/messages.json", self._api_messages)
        if STATIC_DIR.is_dir():
            app.router.add_static("/static/", STATIC_DIR, follow_symlinks=False)
        return app

    async def _index(self, request: web.Request):
        f = STATIC_DIR / "index.html"
        if not f.exists():
            return web.Response(status=503, text="UI files are missing (websdr/apps/aprs/static/index.html)")
        return web.FileResponse(f, headers={"Cache-Control": "no-cache"})

    async def _api_status(self, request: web.Request):
        return web.json_response(self.status())

    async def _api_stations(self, request: web.Request):
        if request.query.get("format") == "csv":
            out = io.StringIO()
            w = csv.writer(out)
            w.writerow(["call", "last_heard", "packets", "lat", "lon", "symbol", "course", "speed_kmh", "altitude_m",
                        "distance_km", "digi", "weather", "comment"])
            for s in self.db.stations.values():
                w.writerow([s["call"], s["last_heard"], s["packets"], s.get("lat"), s.get("lon"), s.get("symbol"),
                            s.get("course"), s.get("speed_kmh"), s.get("altitude_m"), s.get("distance_km"), s["digi"],
                            bool(s["weather"]), s.get("comment")])
            return web.Response(text=out.getvalue(), content_type="text/csv",
                                headers={"Content-Disposition": 'attachment; filename="aprs-stations.csv"'})
        return web.json_response(self.db.listing(track_points=TRACK_ALL))

    async def _api_kml(self, request: web.Request):
        marks = []
        for s in self.db.stations.values():
            if s.get("lat") is None:
                continue
            desc = escape(f"{s.get('symbol_name') or ''} {s.get('comment') or ''}".strip())
            marks.append(f"<Placemark><name>{escape(s['call'])}</name><description>{desc}</description>"
                         f"<Point><coordinates>{s['lon']:.6f},{s['lat']:.6f},{s.get('altitude_m') or 0}</coordinates></Point></Placemark>")
        kml = ('<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
               "<name>APRS</name>" + "".join(marks) + "</Document></kml>")
        return web.Response(text=kml, content_type="application/vnd.google-earth.kml+xml",
                            headers={"Content-Disposition": 'attachment; filename="aprs-stations.kml"'})

    async def _api_packets(self, request: web.Request):
        pks = list(self.packets)
        if request.query.get("format") != "csv":
            return web.json_response(pks)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["id", "time", "src", "dst", "type", "lat", "lon", "raw"])
        for p in pks:
            a = p["aprs"]
            w.writerow([p["id"], p["t"], p["src"], p["dst"], p["ptype"], a.get("lat"), a.get("lon"), p["raw"]])
        return web.Response(text=out.getvalue(), content_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="aprs-packets.csv"'})

    async def _api_messages(self, request: web.Request):
        return web.json_response(list(self.messages))

    async def _sender(self, c: Client) -> None:
        ws = c.ws
        try:
            while True:
                await c.wake.wait()
                c.wake.clear()
                while c.ctl or c.spec is not None or c.frames:
                    if c.ctl:
                        await ws.send_str(c.ctl.popleft())
                    if c.spec is not None:
                        data, c.spec = c.spec, None
                        await ws.send_bytes(data)
                    if c.frames:
                        await ws.send_bytes(c.frames.popleft())
        except (ConnectionResetError, RuntimeError, asyncio.CancelledError):
            pass

    async def _ws(self, request: web.Request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 16)
        await ws.prepare(request)
        self._loop = asyncio.get_running_loop()
        c = Client(ws)
        self.clients.add(c)
        self._cancel_idle()
        c.task = asyncio.ensure_future(self._sender(c))
        try:
            c.ctl.append(self._state_json())
            c.ctl.append(json.dumps({"type": "history", "packets": list(self.packets)[-200:],
                                     "stations": self.db.listing(), "messages": list(self.messages)}))
            c.wake.set()
            try:
                await self.activate()
            except (DeviceError, ValueError, OSError) as e:
                self.error = self.error or str(e)
            self._broadcast_state()
            async for m in ws:
                if m.type != WSMsgType.TEXT:
                    continue
                try:
                    await self._command(c, json.loads(m.data))
                except (ValueError, TypeError, KeyError, DeviceError, OSError) as e:
                    c.ctl.append(json.dumps({"type": "error", "message": str(e)}))
                    c.wake.set()
        finally:
            self.clients.discard(c)
            self._want_audio = any(x.audio for x in self.clients)
            if c.task:
                c.task.cancel()
            if not self.clients:
                self._schedule_idle()
            else:
                self._broadcast_state()
        return ws

    async def _command(self, c: Client, msg: dict) -> None:
        if not isinstance(msg, dict):
            raise ValueError("JSON object expected")
        kind = msg.get("type")
        if kind == "audio":
            c.audio = bool(msg.get("enabled"))
            c.frames.clear()
            self._want_audio = any(x.audio for x in self.clients)
        elif kind == "home":
            lat, lon = msg.get("lat"), msg.get("lon")
            if lat is None or lon is None:
                self.db.set_home(None)
            else:
                lat, lon = float(lat), float(lon)
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError("home out of range")
                self.db.set_home((lat, lon))
            self._last_stations = 0.0
            self._broadcast_state()
        elif kind == "clear":
            self.packets.clear()
            self.messages.clear()
            self._times.clear()
            self.db.clear()
            self._decoded = self._failed = 0
            self._last_stations = 0.0
            for x in list(self.clients):
                x.ctl.append(json.dumps({"type": "cleared"}))
                x.wake.set()
        elif not self._running:
            raise DeviceError(self.error or "receiver is not running")
        elif kind == "hardware":
            await self._hardware({k: msg[k] for k in ("center_hz", "sample_rate", "gain", "ppm") if k in msg})
        elif kind == "channel":
            await self._channel(msg)
        else:
            raise ValueError(f"unknown message type {kind!r}")

    async def shutdown(self) -> None:
        for c in list(self.clients):
            await c.ws.close()
        await self.deactivate()


TRACK_ALL = 200
