"""433 MHz sensor app (rtl_433 style): one shared capture, one shared pulse detector/decoder chain, many viewers.

Protocol on ``GET /ws`` (relative to the mount point ``/ism/``).
Server -> client JSON:
  ``state``    {hardware{center_hz,sample_rate,gain,ppm,kind,name}, channel{freq_hz,offset_hz,fs_ch}, settings{squelch_db,mode,
               burst_gap_ms,min_pulses}, stats{noise_db,level_db,bursts,decoded,unknown,noise_bursts,events,devices,bursts_per_min},
               clients, error}
  ``event``    one decoded reading {seq,t,model,id,channel,fields{...},mic,rssi_db,snr_db,freq_hz,repeats,decoder,mod,burst_id,raw}
  ``repeat``   {seq,repeats}   the same reading was heard again within 3 s (not logged as a new event)
  ``devices``  {devices:[{key,model,id,channel,first_seen,last_seen,count,last{...},history[[t,temp,hum],...]}]}  <= 1/s on change
  ``burst``    an undecoded burst for the unknown-signal list {id,t,freq_hz,mode,n_pulses,duration_ms,snr_db,rssi_db,guess{...}}
               (rate limited)
  ``burst_detail`` answer of ``get_burst``: pulses/gaps (us), envelope or frequency trace, slicer level, guess incl. bit rows,
               clusters, histogram and the decoded event if any;  ``try`` answer of ``get_burst`` with ``try:true``:
               every decoder x train x polarity that validates;  ``cleared``, ``error``.
Binary: ``'S'`` full-capture spectrum, identical to the FM app (1024 bins).
Client -> server JSON: ``hardware`` {center_hz?,sample_rate?,gain?,ppm?}, ``channel`` / ``freq`` {freq_hz}, ``gain`` {gain|null},
  ``squelch`` / ``level`` {db}, ``modulation`` {mode: auto|ook|fsk}, ``settings`` {burst_gap_ms?,min_pulses?}, ``clear``,
  ``get_burst`` {id, try?}.
HTTP: ``/api/devices.json``, ``/api/events.json`` (``?format=csv``), ``/api/bursts/<id>.ook|.json|.cu8``, ``/api/status``.
Capture: default 250 kS/s (opened directly at that rate, like rtl_433); 1.024 / 1.92 / 2.4 MS/s captures are decimated to ~250 kS/s
inside the app (channel offset inside the span is a software mixer).  Burst IQ is exported at the channel rate.
"""
from __future__ import annotations

import asyncio
import base64
import collections
import csv
import io
import json
import logging
import math
import threading
import time
from pathlib import Path

import numpy as np
from aiohttp import WSMsgType, web

from ... import rates
from ...device import DeviceError
from ..base import SdrApp
from ..fm.dsp import NBINS, SpectrumAnalyzer
from .analyzer import analyze, clusters, histogram
from .decoders import decode_burst, try_all
from .dsp import Burst, BurstDetector, ChannelFilter
from .pulses import PulseTrain
from . import rtl433

import struct

log = logging.getLogger("websdr.ism")

STATIC_DIR = Path(__file__).parent / "static"
SAMPLE_RATES = (250000, 1024000, 1920000, 2400000)
MIN_FREQ, MAX_FREQ = 24e6, 1766e6
IDLE_SECONDS = 60.0
STATE_PERIOD = 0.5
CHUNK_PER_SEC = 20
SPECTRUM_FPS = 12
REPEAT_WINDOW_S = 3.0
MAX_EVENTS = 1000
MAX_BURSTS = 200
MAX_CU8 = 24
HISTORY = 60
UNKNOWN_PER_SEC = 3.0
_SPEC_HDR = struct.Struct("<BdfH")


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return _clean(o.tolist())
    if isinstance(o, np.generic):
        o = o.item()
    if isinstance(o, float) and (o != o or o in (float("inf"), float("-inf"))):
        return None
    return o


def _dumps(o) -> str:
    return json.dumps(_clean(o))


class Client:
    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws = ws
        self.ctl: collections.deque = collections.deque()
        self.spec: bytes | None = None
        self.wake = asyncio.Event()
        self.last_state = 0.0
        self.task: asyncio.Task | None = None


class IsmApp(SdrApp):
    id = "ism"
    title = "433 MHz Sensors"
    icon = "🌡️"
    description = "rtl_433-style 433 MHz sensors and pulse analyzer"

    def __init__(self, manager, **opts) -> None:
        super().__init__(manager, **opts)
        self.hw = {"center_hz": 433.92e6, "sample_rate": 250000, "gain": None, "ppm": 0}
        self.ch = {"freq_hz": 433.92e6}
        self.set = {"squelch_db": 9.0, "mode": "auto", "burst_gap_ms": 20.0, "min_pulses": 6}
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
        self._analyzer = SpectrumAnalyzer(self.hw["sample_rate"], NBINS)
        self._chf: ChannelFilter | None = None
        self._det: BurstDetector | None = None
        self._gen = 0
        self._spec_t = 0.0
        # results
        self.events: collections.deque = collections.deque(maxlen=MAX_EVENTS)
        self.devices: dict[str, dict] = {}
        self.bursts: collections.OrderedDict = collections.OrderedDict()     # id -> {"burst": Burst (iq dropped), "event": dict|None}
        self.cu8: collections.OrderedDict = collections.OrderedDict()
        self._seq = 1
        self._burst_id = 1
        self._last_ev: dict[tuple, dict] = {}
        self._dev_dirty = False
        self._dev_t = 0.0
        self._unk_credit = UNKNOWN_PER_SEC
        self._unk_t = time.monotonic()
        self._burst_times: collections.deque = collections.deque(maxlen=400)
        self.counts = {"bursts": 0, "decoded": 0, "unknown": 0}
        self._r433: rtl433.Runner | None = None          # one runner per app: devices keep their own state in it

    # ------------------------------------------------------------ rtl_433 protocol library
    def _rtl433_decode(self, b: Burst, cu8: bytes, devices=None) -> list[dict]:
        """Run the ported rtl_433 decoders on the IQ of one burst; returns results shaped like ``decode_burst``'s."""
        if not cu8:
            return []
        if devices is None:
            if self._r433 is None:
                self._r433 = rtl433.Runner(report_meta=True)
            runner = self._r433
        else:
            runner = rtl433.Runner(devices, report_meta=True)
        from .rtl433 import baseband
        from .rtl433.constants import FSK_DEMOD_MIN_VAL
        from .rtl433.pulse_detect import Demodulator
        from .rtl433.runner import FSK_MODES, iq_to_cu8
        iq = iq_to_cu8(cu8)
        # A cropped burst has no idle time around it: pad it with its own leading / trailing noise so the pulse detector
        # can settle its level estimate before the first pulse and flush the last packet.
        pad = max(64, int(b.fs * 0.012))
        head, tail = iq[: min(len(iq), 256)], iq[-min(len(iq), 256):]
        iq = np.concatenate([np.resize(head, (pad, 2)), iq, np.resize(tail, (pad, 2))])
        need_fm = any(d.modulation >= FSK_DEMOD_MIN_VAL for d in runner.devices)
        env = baseband.envelope_amp_cu8(iq)
        am = baseband.lowpass_am(env)
        fm = baseband.demod_fm_cu8(iq, int(b.fs), 0.1) if need_fm else None
        demod = Demodulator(FSK_MODES["auto"] if need_fm else (), use_mag_est=False, fast=False)
        demod.run(am, fm, int(b.fs), float(b.freq_hz or 433.92e6), runner)
        out = []
        for ev in runner.take_events():
            mod = ev.get("mod")
            skip = {"model", "id", "channel", "mic", "mod", "freq", "freq1", "freq2", "rssi", "snr", "noise", "time"}
            out.append({"model": str(ev.get("model", "?")), "id": ev.get("id", ""), "channel": ev.get("channel"),
                        "fields": {k: v for k, v in ev.items() if k not in skip}, "mic": ev.get("mic", ""),
                        "repeats": 1, "decoder": str(ev.get("model", "?")), "mod": "fsk" if mod == "FSK" else "ook",
                        "raw": ""})
        return out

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
                self.hw["center_hz"] = self.ch["freq_hz"] = float(center_hz)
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
            self._analyzer.reset(hw["sample_rate"])
            self._rebuild()
            self._stop = threading.Event()
            self._running = True
            self._thread = threading.Thread(target=self._reader, args=(dev, self._stop), name="ism-reader", daemon=True)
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
        return self.hw["center_hz"], self.hw["sample_rate"], None

    def status(self) -> dict:
        return {"running": self._running, "clients": len(self.clients), "error": self.error,
                "center_hz": self.hw["center_hz"], "sample_rate": self.hw["sample_rate"], "devices": len(self.devices),
                "events": len(self.events), **self.counts}

    def demo_install(self, device) -> None:
        from .synth import IsmDemo
        demo = IsmDemo()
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
            fs, center, f = self.hw["sample_rate"], self.hw["center_hz"], self.ch["freq_hz"]
            self._gen += 1
            self._chf = ChannelFilter(fs, f - center)
            self._det = BurstDetector(self._chf.fs_out, freq_hz=f, squelch_db=self.set["squelch_db"],
                                      burst_gap_us=self.set["burst_gap_ms"] * 1000.0, min_pulses=self.set["min_pulses"],
                                      mode=self.set["mode"])

    # ------------------------------------------------------------ reader thread
    def _reader(self, dev, stop: threading.Event) -> None:
        loop = self._loop
        try:
            while not stop.is_set():
                fs = int(self.hw["sample_rate"])
                iq = dev.read(max(NBINS, fs // CHUNK_PER_SEC))
                if stop.is_set():
                    break
                msgs: list[str] = []
                spec = None
                now = time.monotonic()
                line = self._analyzer.process(iq)
                if line is not None and now - self._spec_t >= 1.0 / SPECTRUM_FPS:
                    self._spec_t = now
                    spec = _SPEC_HDR.pack(ord("S"), float(self.hw["center_hz"]), float(fs), NBINS) + line.tobytes()
                with self._dsp_lock:
                    chf, det = self._chf, self._det
                    if chf is not None and det is not None and chf.fs_in == fs:
                        bursts = det.process(chf.process(iq))
                    else:
                        bursts = []
                    for b in bursts:
                        msgs += self._handle_burst(b)
                    if self._dev_dirty and now - self._dev_t >= 1.0:
                        self._dev_dirty, self._dev_t = False, now
                        msgs.append(_dumps({"type": "devices", "devices": self._devices_list()}))
                loop.call_soon_threadsafe(self._deliver, spec, msgs)
        except Exception as e:
            if not stop.is_set():
                log.warning("ism reader stopped: %s", e, exc_info=True)
                loop.call_soon_threadsafe(self._on_reader_error, dev, str(e) or type(e).__name__)

    # ------------------------------------------------------------ burst handling (reader thread, under _dsp_lock)
    def _handle_burst(self, b: Burst) -> list[str]:
        b.id = self._burst_id
        self._burst_id += 1
        self.counts["bursts"] += 1
        self._burst_times.append(time.time())
        cu8 = b.cu8()
        b.iq = None
        self.cu8[b.id] = cu8
        while len(self.cu8) > MAX_CU8:
            self.cu8.popitem(last=False)
        rec = {"burst": b, "event": None, "guess": None}
        self.bursts[b.id] = rec
        while len(self.bursts) > MAX_BURSTS:
            self.bursts.popitem(last=False)
        msgs: list[str] = []
        results: list[dict] = []
        try:
            results = self._rtl433_decode(b, cu8)
        except Exception:
            log.debug("rtl433 decode failed", exc_info=True)
        if not results:                                  # legacy decoders as a fallback
            try:
                res = decode_burst(b)
                if res is not None:
                    results = [res]
            except Exception:
                log.debug("decode failed", exc_info=True)
        if results:
            self.counts["decoded"] += 1
            for res in results:
                msgs += self._handle_event(b, res, rec)
        else:
            self.counts["unknown"] += 1
            g = analyze(b.train)
            rec["guess"] = g
            now = time.monotonic()
            self._unk_credit = min(UNKNOWN_PER_SEC * 2, self._unk_credit + (now - self._unk_t) * UNKNOWN_PER_SEC)
            self._unk_t = now
            if self._unk_credit >= 1.0:
                self._unk_credit -= 1.0
                msgs.append(_dumps({"type": "burst", **self._burst_summary(b, g)}))
        return msgs

    @staticmethod
    def _burst_summary(b: Burst, g: dict | None = None) -> dict:
        tr = b.train
        d = {"id": b.id, "t": b.t, "freq_hz": b.freq_hz, "mode": b.mode, "n_pulses": len(tr) if tr else 0,
             "duration_ms": round((tr.duration_us if tr else 0) / 1000.0, 2), "snr_db": round(b.snr_db, 1),
             "rssi_db": round(b.rssi_db, 1)}
        if g:
            d["guess"] = {"modulation": g["modulation"], "short": g["short"], "long": g["long"], "bit_us": g["bit_us"],
                          "reset": g["reset"], "n_rows": len(g["rows"]), "row": g["rows"][0] if g["rows"] else None}
        return d

    def _handle_event(self, b: Burst, res: dict, rec: dict) -> list[str]:
        fields = res["fields"]
        key = (res["model"], str(res["id"]), res.get("channel"))
        sig = (key, json.dumps(fields, sort_keys=True))
        prev = self._last_ev.get(key)
        if prev is not None and prev["sig"] == sig and b.t - prev["t"] <= REPEAT_WINDOW_S:
            prev["t"] = b.t
            ev = prev["event"]
            ev["repeats"] += res["repeats"]
            self.devices[ev["_dev"]]["repeats"] = self.devices[ev["_dev"]].get("repeats", 0) + res["repeats"]
            rec["event"] = {"seq": ev["seq"], "repeat_of": ev["seq"]}
            return [_dumps({"type": "repeat", "seq": ev["seq"], "repeats": ev["repeats"]})]
        ev = {"seq": self._seq, "t": b.t, "model": res["model"], "id": res["id"], "channel": res.get("channel"),
              "fields": fields, "mic": res.get("mic", ""), "rssi_db": round(b.rssi_db, 1), "snr_db": round(b.snr_db, 1),
              "freq_hz": b.freq_hz, "repeats": res["repeats"], "decoder": res["decoder"], "mod": res["mod"],
              "burst_id": b.id, "raw": res.get("raw", "")}
        self._seq += 1
        dkey = f"{res['model']}|{res['id']}|{res.get('channel')}"
        ev["_dev"] = dkey
        self.events.append(ev)
        self._last_ev[key] = {"sig": sig, "t": b.t, "event": ev}
        d = self.devices.get(dkey)
        if d is None:
            d = self.devices[dkey] = {"key": dkey, "model": res["model"], "id": res["id"], "channel": res.get("channel"),
                                      "first_seen": b.t, "count": 0, "history": collections.deque(maxlen=HISTORY),
                                      "repeats": 0}
        d["last_seen"], d["last"] = b.t, dict(fields)
        d["rssi_db"], d["snr_db"], d["count"] = ev["rssi_db"], ev["snr_db"], d["count"] + 1
        d["repeats"] += res["repeats"]
        d["history"].append([round(b.t, 1), fields.get("temperature_C"), fields.get("humidity")])
        self._dev_dirty = True
        self._dev_t = min(self._dev_t, time.monotonic() - 1.0)
        rec["event"] = {"seq": ev["seq"]}
        pub = {k: v for k, v in ev.items() if k != "_dev"}
        return [_dumps({"type": "event", **pub})]

    def _devices_list(self) -> list[dict]:
        out = []
        for d in self.devices.values():
            e = dict(d)
            e["history"] = list(d["history"])
            out.append(e)
        return out

    # ------------------------------------------------------------ event-loop side
    def _deliver(self, spec, msgs) -> None:
        now = time.monotonic()
        for c in list(self.clients):
            if spec is not None:
                c.spec = spec
            if msgs:
                c.ctl.extend(msgs)
            if now - c.last_state >= STATE_PERIOD:
                c.last_state = now
                c.ctl.append(self._state_json())
            c.wake.set()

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
        dev, hw, det = self.device, self.hw, self._det
        now = time.time()
        recent = sum(1 for t in self._burst_times if now - t <= 60.0)
        return {"type": "state",
                "hardware": {"rates": rates.under(SAMPLE_RATES), "center_hz": hw["center_hz"], "sample_rate": hw["sample_rate"], "gain": hw["gain"], "ppm": hw["ppm"],
                             "kind": getattr(dev, "kind", None) or "none", "name": getattr(dev, "name", None) or ""},
                "channel": {"freq_hz": self.ch["freq_hz"], "offset_hz": self.ch["freq_hz"] - hw["center_hz"],
                            "fs_ch": float(self._chf.fs_out) if self._chf else None},
                "settings": dict(self.set),
                "stats": {"noise_db": det.noise_db if det and det.noise else None, "level_db": det.level_db if det else None,
                          "noise_bursts": det.noise_bursts if det else 0, "events": len(self.events),
                          "devices": len(self.devices), "bursts_per_min": recent, **self.counts},
                "clients": len(self.clients), "error": self.error}

    def _state_json(self) -> str:
        return _dumps(self._state())

    def _broadcast_state(self) -> None:
        txt = self._state_json()
        for c in list(self.clients):
            c.ctl.append(txt)
            c.wake.set()

    def _broadcast(self, txt: str) -> None:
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
                    self._analyzer.reset(rate)
            if msg.get("center_hz") is not None:
                f = float(msg["center_hz"])
                if not MIN_FREQ <= f <= MAX_FREQ:
                    raise ValueError("center_hz out of range")
                if dev is not None:
                    dev.retune(f)
                hw["center_hz"] = f
                self.ch["freq_hz"] = f
                self._analyzer.reset()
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
        f = float(msg["freq_hz"])
        if not MIN_FREQ <= f <= MAX_FREQ:
            raise ValueError("freq_hz out of range")
        fs, center = self.hw["sample_rate"], self.hw["center_hz"]
        if fs >= 1_000_000 and abs(f - center) <= 0.35 * fs:
            self.ch["freq_hz"] = f                      # inside the capture: software mixer only
            self._rebuild()
            self._broadcast_state()
        else:
            await self._hardware({"center_hz": f})

    # ------------------------------------------------------------ burst detail
    def _burst_detail(self, bid: int, do_try: bool) -> list[dict]:
        rec = self.bursts.get(bid)
        if rec is None:
            raise ValueError("unknown burst id (too old?)")
        b: Burst = rec["burst"]
        tr = b.train
        g = rec["guess"] or analyze(tr)
        evrec = rec["event"]
        det = {"type": "burst_detail", "id": b.id, "t": b.t, "freq_hz": b.freq_hz, "fs": b.fs, "mode": b.mode,
               "snr_db": round(b.snr_db, 1), "rssi_db": round(b.rssi_db, 1), "noise_db": round(b.noise_db, 1),
               "has_ook": b.ook is not None, "has_fsk": b.fsk is not None, "has_iq": b.id in self.cu8,
               "train": tr.to_json(1500) if tr else None, "guess": g,
               "trace": None if b.trace is None else [round(float(x), 1) for x in b.trace],
               "trace_kind": "freq_khz" if b.mode == "fsk" else "env_db", "trace_thr": round(b.trace_thr, 2),
               "trace_dt_us": b.trace_dt_us, "event": evrec,
               "hist_pulse": histogram(tr.pulses) if tr else [], "hist_gap": histogram(tr.gaps[:-1]) if tr else [],
               "duration_ms": round((tr.duration_us if tr else 0) / 1000.0, 2)}
        out = [det]
        if do_try:
            decoded = try_all(b)
            cu8 = self.cu8.get(b.id)
            if cu8:                                      # every rtl_433 protocol, including the disabled-by-default ones
                try:
                    for r in self._rtl433_decode(b, cu8, devices=rtl433.get_devices(disabled=1)):
                        r["train"] = r["mod"]
                        decoded.append(r)
                except Exception:
                    log.debug("rtl433 try failed", exc_info=True)
            out.append({"type": "try", "id": b.id, "decoded": decoded, "guess": g})
        return out

    def _ook_text(self, b: Burst) -> str:
        tr = b.train
        lines = [";pulse data", ";version 1", f";timescale 1us", f";created {time.strftime('%Y-%m-%d %H:%M:%S')}",
                 f";freq {b.freq_hz:.0f}", f";mode {b.mode}", ";pulse\tgap"]
        if tr:
            for p, g in zip(tr.pulses, tr.gaps):
                lines.append(f"{int(round(p))} {int(round(min(g, 99999)))}")
        lines.append(";end")
        return "\n".join(lines) + "\n"

    # ------------------------------------------------------------ http / ws
    def subapp(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._index)
        app.router.add_get("/ws", self._ws)
        app.router.add_get("/api/status", self._api_status)
        app.router.add_get("/api/devices.json", self._api_devices)
        app.router.add_get("/api/events.json", self._api_events)
        app.router.add_get("/api/bursts/{name}", self._api_burst)
        app.router.add_post("/api/bursts/{bid}/send-to-tx", self._api_send_tx)
        if STATIC_DIR.is_dir():
            app.router.add_static("/static/", STATIC_DIR, follow_symlinks=False)
        return app

    async def _index(self, request: web.Request):
        f = STATIC_DIR / "index.html"
        if not f.exists():
            return web.Response(status=503, text="UI files are missing (websdr/apps/ism/static/index.html)")
        return web.FileResponse(f, headers={"Cache-Control": "no-cache"})

    async def _api_status(self, request: web.Request):
        return web.json_response(_clean(self.status()))

    async def _api_devices(self, request: web.Request):
        with self._dsp_lock:
            return web.json_response(_clean(self._devices_list()))

    async def _api_events(self, request: web.Request):
        with self._dsp_lock:
            evs = [{k: v for k, v in e.items() if k != "_dev"} for e in self.events]
        if request.query.get("format") != "csv":
            return web.json_response(_clean(evs))
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["time", "model", "id", "channel", "temperature_C", "humidity", "battery_ok", "other_fields", "rssi_db",
                    "snr_db", "freq_hz", "repeats", "decoder", "raw"])
        for e in evs:
            f = dict(e["fields"])
            t, h, bat = f.pop("temperature_C", ""), f.pop("humidity", ""), f.pop("battery_ok", "")
            w.writerow([time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(e["t"])), e["model"], e["id"], e["channel"], t, h,
                        bat, json.dumps(f) if f else "", e["rssi_db"], e["snr_db"], f"{e['freq_hz']:.0f}", e["repeats"],
                        e["decoder"], e["raw"]])
        return web.Response(text=out.getvalue(), content_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="ism-events.csv"'})

    def attach_tx(self, tx_app) -> None:
        """Called once by ``cli.make_apps``: lets 'Send to Transmit library' store a burst's IQ in the Transmit app's library."""
        self.tx_app = tx_app

    async def _api_send_tx(self, request: web.Request):
        tx = getattr(self, "tx_app", None)
        if tx is None:
            return web.json_response({"error": "the Transmit app is not available"}, status=503)
        try:
            bid = int(request.match_info["bid"])
        except ValueError:
            raise web.HTTPNotFound()
        with self._dsp_lock:
            rec, cu8 = self.bursts.get(bid), self.cu8.get(bid)
            if rec is None or not cu8:
                return web.json_response({"error": "the IQ of this burst is no longer kept"}, status=404)
            b = rec["burst"]
            fs, freq = int(b.fs), float(b.freq_hz or 0)
        try:
            meta = await asyncio.get_running_loop().run_in_executor(
                None, lambda: tx.add_capture_bytes(cu8, "cu8", freq, fs, f"433 sensors burst {bid}", "", "433 MHz sensors app"))
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"id": meta["id"], "name": meta["name"]})

    async def _api_burst(self, request: web.Request):
        name = request.match_info["name"]
        try:
            stem, ext = name.rsplit(".", 1)
            bid = int(stem)
        except ValueError:
            raise web.HTTPNotFound()
        with self._dsp_lock:
            rec = self.bursts.get(bid)
            cu8 = self.cu8.get(bid)
            if rec is None:
                raise web.HTTPNotFound(text="unknown burst")
            b: Burst = rec["burst"]
            if ext == "ook":
                return web.Response(text=self._ook_text(b), content_type="text/plain",
                                    headers={"Content-Disposition": f'attachment; filename="burst-{bid}.ook"'})
            if ext == "json":
                body = {"id": bid, "t": b.t, "freq_hz": b.freq_hz, "mode": b.mode, "snr_db": b.snr_db,
                        "train": b.train.to_json(100000) if b.train else None, "guess": rec["guess"]}
                return web.json_response(_clean(body), headers={"Content-Disposition": f'attachment; filename="burst-{bid}.json"'})
            if ext == "cu8":
                if cu8 is None:
                    raise web.HTTPNotFound(text="IQ of this burst is no longer kept")
                fn = f"burst-{bid}-{int(b.fs)}Hz-{int(b.freq_hz)}.cu8"
                return web.Response(body=cu8, content_type="application/octet-stream",
                                    headers={"Content-Disposition": f'attachment; filename="{fn}"'})
        raise web.HTTPNotFound()

    async def _sender(self, c: Client) -> None:
        ws = c.ws
        try:
            while True:
                await c.wake.wait()
                c.wake.clear()
                while c.ctl or c.spec is not None:
                    if c.ctl:
                        await ws.send_str(c.ctl.popleft())
                    if c.spec is not None:
                        data, c.spec = c.spec, None
                        await ws.send_bytes(data)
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
            with self._dsp_lock:
                c.ctl.append(_dumps({"type": "devices", "devices": self._devices_list()}))
                for e in list(self.events)[-200:]:
                    c.ctl.append(_dumps({"type": "event", "hist": True, **{k: v for k, v in e.items() if k != "_dev"}}))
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
        if kind == "get_burst":
            with self._dsp_lock:
                out = self._burst_detail(int(msg["id"]), bool(msg.get("try")))
            for o in out:
                c.ctl.append(_dumps(o))
            c.wake.set()
        elif kind == "clear":
            with self._dsp_lock:
                self.events.clear()
                self.devices.clear()
                self.bursts.clear()
                self.cu8.clear()
                self._last_ev.clear()
                self.counts.update(bursts=0, decoded=0, unknown=0)
                self._burst_times.clear()
            self._broadcast(json.dumps({"type": "cleared"}))
            self._broadcast(_dumps({"type": "devices", "devices": []}))
            self._broadcast_state()
        elif kind in ("squelch", "level"):
            db = float(msg["db"])
            if not 3.0 <= db <= 30.0:
                raise ValueError("squelch db must be 3..30")
            self.set["squelch_db"] = db
            if self._det:
                self._det.squelch_db = db
            self._broadcast_state()
        elif kind == "modulation":
            if msg["mode"] not in ("auto", "ook", "fsk"):
                raise ValueError("mode must be auto, ook or fsk")
            self.set["mode"] = msg["mode"]
            if self._det:
                self._det.mode = msg["mode"]
            self._broadcast_state()
        elif kind == "settings":
            if msg.get("burst_gap_ms") is not None:
                v = float(msg["burst_gap_ms"])
                if not 2.0 <= v <= 200.0:
                    raise ValueError("burst_gap_ms must be 2..200")
                self.set["burst_gap_ms"] = v
                if self._det:
                    self._det.burst_gap_us = v * 1000.0
            if msg.get("min_pulses") is not None:
                v = int(msg["min_pulses"])
                if not 2 <= v <= 200:
                    raise ValueError("min_pulses must be 2..200")
                self.set["min_pulses"] = v
                if self._det:
                    self._det.min_pulses = v
            self._broadcast_state()
        elif not self._running:
            raise DeviceError(self.error or "receiver is not running")
        elif kind == "hardware":
            await self._hardware({k: msg[k] for k in ("center_hz", "sample_rate", "gain", "ppm") if k in msg})
        elif kind in ("channel", "freq"):
            await self._channel(msg)
        elif kind == "gain":
            await self._hardware({"gain": msg.get("gain")})
        else:
            raise ValueError(f"unknown message type {kind!r}")

    async def shutdown(self) -> None:
        for c in list(self.clients):
            await c.ws.close()
        await self.deactivate()
