"""Spectrum analyzer app: the receivers are stepped across a range (rtl_power style), the sweeps are stitched, analysed
for activity and streamed to every viewer.  One shared sweeper, many clients.  With several receivers free in the pool
the sweep is split between them (elastic leases: another app can take one at any time), the receivers are level
calibrated against each other, a range that fits in their combined span is shown continuously ("live" mode, no
retuning) and one spare receiver can follow a signal and play it ("follow" companion).

Protocol on ``GET /ws``.
Server -> client JSON:
  ``state``   {range{start_hz,stop_hz,bin_hz(effective),requested_bin_hz}, hardware{center_hz,sample_rate,gain,ppm,kind,name,
              fft_size,usable_bins}, sweeping, steps, bins, sweep_ms, step_ms, sweeps_per_s, progress, noise_floor_db,
              threshold_db, params{sample_rate,gain,ppm,dwell_ms,settle_ms,order,dc_cover}, sweep_id, learning, clients, error,
              mode{kind:"sweep"|"live",requested,reason,text,live_hz}, options{use_all,max_devices,mode},
              devices[{slot,name,kind,index,role,state,start_hz,stop_hz,offset_db,offset_auto_db,offset_manual,ppm_diff,
              step_ms,steps_done,error}], segments[{start_hz,stop_hz,slot}] (who measured what in the last sweep),
              free_slots, speedup{single_sweep_ms,factor,receivers}, calibration{age_s,running}, gaps, listen|null}
  ``signals`` {signals:[{id,freq_hz,bw_hz,peak_db,max_db,snr_db,first_seen,last_seen,hits,sweeps,duty,active}]}  ~1/s
  ``alert``   {signal}   a new signal was confirmed          ``cleared`` (after ``reset``)       ``error`` {message}
  ``listen``  {active,freq_hz,mode,bandwidth_hz,level_db,squelch_db,open,slot,name,auto,reason?}  follow companion status
Binary (dB = -130 + v*0.5; bin g is centred on start_hz + g*bin_hz):
  'W' [u8][u32 sweep_id][f64 start_hz][f64 bin_hz][u32 nbins][nbins x u8]            one complete sweep (a "line" in live mode)
  'P' [u8][u32 sweep_id][f64 start_hz][f64 bin_hz][u32 nbins][u32 first_bin][n x u8]  partial update of the running sweep
  'H' [u8][f64 start_hz][f64 bin_hz][u32 nbins][nbins x u8]   heat strip, 0..255 = 0..100 % of sweeps/lines active   ~1/s
  'N' (extension) same layout as 'H': per-bin noise floor in the 'W' scale, ~1/s
  'A' [u8][u32 rate=48000][u8 channels][int16 LE PCM]   follow-companion audio, identical to the FM app (only if enabled)
Client -> server JSON: ``range`` {start_hz,stop_hz,bin_hz}, ``sweep`` {sample_rate?,gain?,ppm?,dwell_ms?,settle_ms?,order?,dc_cover?},
  ``threshold`` {db}, ``pause`` / ``resume`` / ``reset``,
  ``devices`` {use_all?,max_devices?,mode?("auto"|"sweep"|"live")}, ``calibrate`` (measure now),
  ``calibration`` {slot,offset_db|null} (manual level offset, null = automatic),
  ``listen`` {freq_hz,mode?,bandwidth_hz?} / ``unlisten``, ``follow`` {auto}, ``squelch`` {db|null}, ``audio`` {enabled}.
HTTP: ``/api/status``, ``/api/export.csv`` (last sweep), ``/api/signals.csv``.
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

import numpy as np
from aiohttp import WSMsgType, web

from ... import rates
from ...device import DeviceError
from ..base import SdrApp
from .classify import is_ambiguous, suggest
from .dsp import (ORDERS, ActivityTracker, NoiseFloor, StepAnalyzer, SweepPlan, choose_plan, dwell_samples,
                  effective_averages, estimate_offset_db, peak_offset_hz, to_u8)
from .engine import PARTIAL_PERIOD, Shard, StreamTap, SweepRun          # noqa: F401  (StreamTap re-exported)
from .follow import MODES as FOLLOW_MODES
from .follow import Follower, guess_mode

log = logging.getLogger("websdr.sweep")

STATIC_DIR = Path(__file__).parent / "static"
SAMPLE_RATES = (1024000, 1920000, 2048000, 2400000, 2560000)
MIN_HZ, MAX_HZ = 24e6, 1766e6
IDLE_SECONDS = 60.0
STATE_PERIOD = 0.25
AUX_PERIOD = 1.0                    # heat strip / noise floor / signal list
POLL_SECONDS = 3.0                  # how often free receivers are looked for
CAL_PERIOD = 60.0                   # sweep mode: re-measure the inter-receiver offsets this often
MAX_ALERTS_PER_SWEEP = 10
LIVE_LEARN_S, LIVE_HOLD_S, LIVE_HEAT_S = 1.5, 0.5, 10.0
_W_HDR = struct.Struct("<BIddI")
_H_HDR = struct.Struct("<BddI")


def _json_clean(o):
    if isinstance(o, dict):
        return {str(k): _json_clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_clean(v) for v in o]
    if isinstance(o, np.generic):
        o = o.item()
    if isinstance(o, float) and (o != o or o in (float("inf"), float("-inf"))):
        return None
    return o


def _dumps(o) -> str:
    return json.dumps(_json_clean(o))


class Client:
    def __init__(self, ws: web.WebSocketResponse) -> None:
        self.ws = ws
        self.ctl: collections.deque = collections.deque()               # JSON texts, never dropped
        self.lines: collections.deque = collections.deque(maxlen=120)   # 'W'/'P' frames in order
        self.audio: collections.deque = collections.deque(maxlen=40)    # 'A' frames, oldest dropped
        self.want_audio = False
        self.aux: dict[str, bytes] = {}                                 # latest 'H' / 'N'
        self.wake = asyncio.Event()
        self.last_state = 0.0
        self.task: asyncio.Task | None = None


class SweepApp(SdrApp):
    id = "sweep"
    title = "Analyzer"
    icon = "📊"
    description = "Spectrum Analyzer"

    def __init__(self, manager, **opts) -> None:
        super().__init__(manager, **opts)
        self.rng = {"start_hz": 430e6, "stop_hz": 450e6, "bin_hz": 5000.0}
        self.sw = {"sample_rate": rates.pick(2400000, SAMPLE_RATES), "gain": 30.0, "ppm": 0, "dwell_ms": 5.0, "settle_ms": 10.0,
                   "order": "linear", "dc_cover": False}
        self.opt = {"use_all": True, "max_devices": int(opts.get("max_devices", 0)), "mode": "auto",
                    "live_hz": float(opts.get("live_hz", 20.0))}
        self.threshold_db = 8.0
        self.clients: set[Client] = set()
        self.device = None                      # primary receiver's device
        self.shards: list[Shard] = []           # receivers taking part in the sweep (primary first); loop thread only
        self._shards_ver = 0
        self.follow: Follower | None = None
        self.follow_auto = False
        self.follow_squelch: float | None = None
        self._follow_t = 0.0
        self._last_listen_msg = 0.0
        self.error: str | None = None
        self.plan = SweepPlan(430e6, 450e6, 5000.0, self.sw["sample_rate"])
        self._ver = 0
        self._cfg = (0, self.plan, dict(self.sw), dict(self.opt))
        self._paused = False
        self._reset_flag = False
        self._cal_request = False
        self._thread: threading.Thread | None = None
        self._poll_task: asyncio.Task | None = None
        self._stop = threading.Event()
        self._act_lock: asyncio.Lock | None = None
        self._reb_lock: asyncio.Lock | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._running = False
        # measurements (written by the sweeper thread, read by the loop)
        self._run: SweepRun | None = None
        self._progress = 0.0
        self._sweep_ms = 0.0
        self._step_ms = 0.0
        self._sweeps_per_s = 0.0
        self._sweep_id = 0
        self._noise_db: float | None = None
        self._center_now = self.plan.centres[0]
        self._learning = True
        self._kind = "sweep"
        self._mode_reason = ""
        self._active_plan = self.plan
        self._segments: list[dict] = []
        self._cal_t = 0.0
        self._cal_running = False
        self._gaps = 0
        self._info = {"fft_size": self.plan.fft_size, "usable_bins": self.plan.usable_bins, "navg": 0.0,
                      "dwell_samples": 0}
        self._last: dict | None = None          # {"start","bin","db","floor","active"} of the last complete sweep
        self._signals: list[dict] = []

    # ------------------------------------------------------------ lifecycle
    async def activate(self, start_hz=None, stop_hz=None, bin_hz=None, **cfg) -> None:
        self._loop = asyncio.get_running_loop()
        if self._act_lock is None:
            self._act_lock = asyncio.Lock()
            self._reb_lock = asyncio.Lock()
        async with self._act_lock:
            self._cancel_idle()
            if self._running:
                return
            if start_hz or stop_hz or bin_hz:
                self._set_range({"start_hz": start_hz or self.rng["start_hz"], "stop_hz": stop_hz or self.rng["stop_hz"],
                                 "bin_hz": bin_hz or self.rng["bin_hz"]})
            if cfg:
                self._set_sweep({k: v for k, v in cfg.items() if k in self.sw})
            slot = await self.manager.acquire(self, freq_hz=self.rng["start_hz"])
            dev = self.manager.new_device(slot)
            try:
                sh = await self._open_shard(slot, dev, primary=True)
            except Exception as e:
                self.error = str(e) or type(e).__name__
                await self.manager.release(self)
                raise DeviceError(self.error) from e
            self.error = None
            self.device = dev
            self.shards = [sh]
            self._shards_ver += 1
            self._stop = threading.Event()
            self._running = True
            await self._rebalance(force=True)
            self._thread = threading.Thread(target=self._sweeper, args=(self._stop,), name="sweep-reader", daemon=True)
            self._thread.start()
            self._poll_task = asyncio.ensure_future(self._poll())
        self._broadcast_state()

    async def _open_shard(self, slot, dev, primary: bool) -> Shard:
        sw, plan = dict(self.sw), self.plan
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(
                None, lambda: dev.open(float(plan.centres[0]), sw["sample_rate"], sw["gain"], sw["ppm"]))
        except Exception:
            try:
                dev.close()
            except Exception:
                pass
            raise
        sh = Shard(slot, dev, primary)
        sh.applied = {"sample_rate": sw["sample_rate"], "gain": sw["gain"], "ppm": sw["ppm"]}
        return sh

    async def deactivate(self) -> None:
        self._cancel_idle()
        if not (self._running or self._thread or self.shards or self.follow):
            return
        self._running = False
        self._stop.set()
        shards, thread, follow = self.shards, self._thread, self.follow
        self.shards, self.device, self._thread, self.follow = [], None, None, None
        self._shards_ver += 1
        if self._poll_task is not None:
            self._poll_task.cancel()
            self._poll_task = None
        run = self._run
        if run is not None:
            run.abort.set()
        loop = asyncio.get_running_loop()
        if follow is not None:
            follow.stop()
            await loop.run_in_executor(None, lambda: (follow.dev.close(), follow.join(3)))
        for sh in shards:
            sh.stop.set()
        await asyncio.gather(*(loop.run_in_executor(None, sh.close) for sh in shards))
        if thread is not None:
            await loop.run_in_executor(None, lambda: thread.join(timeout=5))
        await self.manager.release(self)
        if self.clients and not self.error:
            self.error = "The dongle is in use by another application"
        self._broadcast_state()
        self._broadcast(json.dumps({"type": "listen", "active": False, "reason": "sweep stopped"}))

    def status(self) -> dict:
        return {"running": self._running, "clients": len(self.clients), "error": self.error, "range": dict(self.rng),
                "sweeping": self._running and not self._paused, "sweep_ms": self._sweep_ms,
                "sweeps_per_s": self._sweeps_per_s, "signals": len(self._signals), "mode": self._kind,
                "receivers": [s.id for s in self.shards], "listening": self.follow.freq_hz if self.follow else None}

    def demo_install(self, device) -> None:
        from .synth import SweepDemo
        demo = SweepDemo()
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

    # ------------------------------------------------------------ receivers (event-loop side)
    def _cap(self) -> int:
        """How many receivers the sweeper may use."""
        if not self.opt["use_all"]:
            return 1
        return self.opt["max_devices"] if self.opt["max_devices"] > 0 else 99

    async def _rebalance(self, force: bool = False) -> None:
        """Pick up free receivers / release the ones the current plan does not need."""
        if not self._running or self._reb_lock is None:
            return
        if self._reb_lock.locked() and not force:
            return
        async with self._reb_lock:
            if not self._running:
                return
            have = len(self.shards)
            possible = max(1, min(self._cap(), have + len(self.manager.free_slots(self.rng["start_hz"], self.rng["stop_hz"]))))
            r, sw = self.rng, self.sw
            kind, plan, _ = choose_plan(r["start_hz"], r["stop_hz"], r["bin_hz"], sw["sample_rate"], possible,
                                        self.opt["mode"], sw["order"], sw["dc_cover"])
            want = max(1, min(plan.n_steps, possible) if kind == "live" else possible)
            if have > want:
                for sh in [s for s in self.shards if not s.primary][::-1][:have - want]:
                    await self._remove_shard(sh, release=True)
            elif have < want:
                slots = await self.manager.acquire_extra(self, want - have, self._on_revoke,
                                                         self.rng["start_hz"], self.rng["stop_hz"])
                opened = await asyncio.gather(*(self._try_open_extra(s) for s in slots))
                new = [sh for sh in opened if sh is not None]
                if new and self._running:
                    self.shards = self.shards + new
                    self._shards_ver += 1
                elif new:
                    for sh in new:
                        await asyncio.get_running_loop().run_in_executor(None, sh.close)
                        await self.manager.release(self, sh.slot)
            self._broadcast_state()

    async def _try_open_extra(self, slot) -> Shard | None:
        try:
            dev = self.manager.new_device(slot)
            return await self._open_shard(slot, dev, primary=False)
        except Exception as e:
            log.warning("receiver %s could not be opened: %s", slot.id, e)
            await self.manager.release(self, slot)
            return None

    async def _poll(self) -> None:
        while self._running:
            await asyncio.sleep(POLL_SECONDS)
            try:
                await self._rebalance()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("rebalance failed")

    async def _remove_shard(self, sh: Shard, why: str | None = None, release: bool = True) -> None:
        if sh not in self.shards or sh.primary:
            return
        self.shards = [s for s in self.shards if s is not sh]
        self._shards_ver += 1
        run = self._run
        if run is not None:
            run.kill(sh)
        sh.stop.set()
        await asyncio.get_running_loop().run_in_executor(None, sh.close)
        if release:
            await self.manager.release(self, sh.slot)
        if why:
            log.info("receiver %s left the sweep: %s", sh.id, why)
        self._broadcast_state()

    async def _on_revoke(self, slot) -> None:
        """The manager needs this receiver for another app: stop using it cleanly (the sweep carries on without it)."""
        f = self.follow
        if f is not None and f.slot is slot:
            await self._stop_follow("receiver handed over to another application", release=True)
            return
        sh = next((s for s in self.shards if s.slot is slot), None)
        if sh is not None:
            await self._remove_shard(sh, "revoked", release=True)

    def _on_shard_failed(self, sh: Shard, msg: str) -> None:
        if not self._running or sh not in self.shards:
            return
        if sh.primary:
            self._on_reader_error(sh.dev, msg)
        else:
            asyncio.ensure_future(self._remove_shard(sh, msg, release=True))

    # ------------------------------------------------------------ follow companion (event-loop side)
    async def _start_follow(self, freq: float, mode: str | None = None, bw: float | None = None) -> None:
        if not self._running:
            raise ValueError("the sweep is not running")
        mode = mode or guess_mode(freq, bw)
        if mode not in FOLLOW_MODES:
            raise ValueError(f"mode must be one of {FOLLOW_MODES}")
        f = self.follow
        if f is not None:
            f.retarget(freq, mode, bw)
            self._follow_t = time.monotonic()
            self._push_listen()
            return
        async with self._reb_lock:
            got = await self.manager.acquire_extra(self, 1, self._on_revoke, freq)
            if not got and len([s for s in self.shards if not s.primary]) >= 1:
                await self._remove_shard([s for s in self.shards if not s.primary][-1], "lent to follow", release=True)
                got = await self.manager.acquire_extra(self, 1, self._on_revoke, freq)
            if not got:
                raise ValueError("no free receiver to listen with (an extra receiver is needed)")
            slot = got[0]
            loop = asyncio.get_running_loop()
            dev = self.manager.new_device(slot)
            sw = dict(self.sw)
            from .follow import OFFSET_FRAC, RATE
            try:
                await loop.run_in_executor(None, lambda: dev.open(freq + OFFSET_FRAC * RATE, RATE, sw["gain"], sw["ppm"]))
            except Exception as e:
                try:
                    dev.close()
                finally:
                    await self.manager.release(self, slot)
                raise DeviceError(str(e) or type(e).__name__) from e
            f = Follower(slot, dev, lambda frames: loop.call_soon_threadsafe(self._deliver_audio, frames),
                         lambda msg: loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._stop_follow(msg, True))))
            f.set_squelch(self.follow_squelch)
            self.follow = f
            self._follow_t = time.monotonic()
            f.start(freq, mode, bw)
        self._push_listen()

    async def _stop_follow(self, reason: str = "", release: bool = True) -> None:
        f, self.follow = self.follow, None
        if f is None:
            return
        f.stop()
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, lambda: (f.dev.close(), f.join(3)))
        if release:
            await self.manager.release(self, f.slot)
        self._broadcast(_dumps({"type": "listen", "active": False, "reason": reason, "auto": self.follow_auto}))
        self._broadcast_state()

    def _listen_msg(self) -> dict:
        f = self.follow
        if f is None:
            return {"type": "listen", "active": False, "auto": self.follow_auto, "squelch_db": self.follow_squelch}
        return {"type": "listen", **f.info(), "auto": self.follow_auto}

    def _push_listen(self) -> None:
        self._last_listen_msg = time.monotonic()
        self._broadcast(_dumps(self._listen_msg()))

    def _deliver_audio(self, frames) -> None:
        if self.follow is None:
            return
        for c in list(self.clients):
            if c.want_audio:
                c.audio.extend(frames)
                c.wake.set()
        if time.monotonic() - self._last_listen_msg > 0.25:
            self._push_listen()

    async def _auto_follow(self, alerts: list[dict]) -> None:
        if not alerts or not self.follow_auto or not self._running:
            return
        now = time.monotonic()
        if self.follow is not None:
            cur = self.follow.freq_hz
            busy = any(abs(s["freq_hz"] - cur) < max(2 * self._active_plan.bin_hz, 10e3) and s["active"]
                       for s in self._signals)
            if busy and now - self._follow_t < 60:
                return
            if now - self._follow_t < 5:
                return
        best = max(alerts, key=lambda a: a.get("snr_db", 0))
        try:
            await self._start_follow(best["freq_hz"], None, best.get("bw_hz"))
        except (ValueError, DeviceError, OSError) as e:
            log.info("auto-follow failed: %s", e)

    # ------------------------------------------------------------ parameters
    def _bump(self) -> None:
        self._ver += 1
        self._cfg = (self._ver, self.plan, dict(self.sw), dict(self.opt))

    def _set_range(self, msg: dict) -> None:
        a, b, r = float(msg["start_hz"]), float(msg["stop_hz"]), float(msg["bin_hz"])
        if not (MIN_HZ <= a < b <= MAX_HZ):
            raise ValueError(f"range must satisfy {MIN_HZ / 1e6:g} MHz <= start < stop <= {MAX_HZ / 1e6:g} MHz")
        if not 100.0 <= r <= 2e6:
            raise ValueError("bin_hz must be 100..2000000")
        plan = SweepPlan(a, b, r, self.sw["sample_rate"], order=self.sw["order"], dc_cover=self.sw["dc_cover"])
        self.rng = {"start_hz": a, "stop_hz": b, "bin_hz": r}
        self.plan = plan
        self._bump()

    def _set_sweep(self, msg: dict) -> None:
        sw = dict(self.sw)
        if msg.get("sample_rate") is not None:
            rate = int(msg["sample_rate"])
            if rate not in rates.under(SAMPLE_RATES):
                raise ValueError(f"sample_rate must be one of {rates.under(SAMPLE_RATES)}")
            sw["sample_rate"] = rate
        if "gain" in msg:
            sw["gain"] = None if msg["gain"] is None else float(msg["gain"])
        if msg.get("ppm") is not None:
            sw["ppm"] = int(msg["ppm"])
        if msg.get("dwell_ms") is not None:
            d = float(msg["dwell_ms"])
            if not 0.0 <= d <= 2000:
                raise ValueError("dwell_ms must be 0..2000")
            sw["dwell_ms"] = d
        if msg.get("settle_ms") is not None:
            s = float(msg["settle_ms"])
            if not 0.0 <= s <= 1000:
                raise ValueError("settle_ms must be 0..1000")
            sw["settle_ms"] = s
        if msg.get("order") is not None:
            if msg["order"] not in ORDERS:
                raise ValueError(f"order must be one of {ORDERS}")
            sw["order"] = msg["order"]
        if msg.get("dc_cover") is not None:
            sw["dc_cover"] = bool(msg["dc_cover"])
        r = self.rng
        plan = SweepPlan(r["start_hz"], r["stop_hz"], r["bin_hz"], sw["sample_rate"], order=sw["order"],
                         dc_cover=sw["dc_cover"])
        self.sw, self.plan = sw, plan
        self._bump()

    def _set_devices(self, msg: dict) -> None:
        opt = dict(self.opt)
        if "use_all" in msg:
            opt["use_all"] = bool(msg["use_all"])
        if msg.get("max_devices") is not None:
            m = int(msg["max_devices"])
            if not 0 <= m <= 32:
                raise ValueError("max_devices must be 0..32 (0 = all)")
            opt["max_devices"] = m
        if msg.get("mode") is not None:
            if msg["mode"] not in ("auto", "sweep", "live"):
                raise ValueError("mode must be auto, sweep or live")
            opt["mode"] = msg["mode"]
        self.opt = opt
        self._bump()

    # ------------------------------------------------------------ sweeper thread
    def _sweeper(self, stop: threading.Event) -> None:
        loop = self._loop
        ctx = None
        sig = None
        times: collections.deque = collections.deque(maxlen=12)
        try:
            while not stop.is_set():
                shards = [s for s in list(self.shards) if not s.stop.is_set()]
                if self._paused or not shards:
                    stop.wait(0.05)
                    continue
                cfg = self._cfg
                tkey = tuple(s.id for s in shards)
                new_sig = self._signature(cfg, shards)
                if ctx is None or new_sig != sig:
                    sig = new_sig
                    ctx = self._build(shards, cfg, tkey)
                    times.clear()
                    loop.call_soon_threadsafe(self._broadcast_state)
                elif tkey != ctx["tkey"]:                       # same plan, other receivers: keep the statistics
                    self._attach(ctx, shards, cfg, tkey)
                    loop.call_soon_threadsafe(self._broadcast_state)
                if self._reset_flag:
                    self._reset_flag = False
                    ctx["floor"].reset()
                    ctx["tracker"].reset()
                    ctx["sweeps"] = 0
                    loop.call_soon_threadsafe(self._on_cleared)
                if ctx["kind"] == "sweep" and len(shards) > 1 and (
                        ctx["cal_pending"] or self._cal_request or time.monotonic() - ctx["cal_t"] > CAL_PERIOD):
                    self._calibrate(ctx, shards, stop)
                    if stop.is_set():
                        break
                run = self._live_pass(ctx, shards, stop) if ctx["kind"] == "live" else self._sweep_pass(ctx, shards, stop)
                for sh in (run.failed if run else []):
                    loop.call_soon_threadsafe(self._on_shard_failed, sh, sh.error or "device error")
                if run is not None and run.done >= run.plan.n_steps and not run.abort.is_set():
                    self._finish_pass(ctx, run)
                    times.append(time.monotonic())
                    if len(times) >= 2:
                        self._sweeps_per_s = (len(times) - 1) / (times[-1] - times[0])
                    elif self._sweep_ms:
                        self._sweeps_per_s = 1000.0 / self._sweep_ms
        except Exception as e:                        # device died, or closed under us
            if not stop.is_set():
                log.warning("sweep reader stopped: %s", e, exc_info=True)
                loop.call_soon_threadsafe(self._on_reader_error, self.device, str(e) or type(e).__name__)
        finally:
            self._run = None

    def _signature(self, cfg, shards):
        _, _, sw, opt = cfg
        r = self.rng
        kind, plan, _ = choose_plan(r["start_hz"], r["stop_hz"], r["bin_hz"], sw["sample_rate"], len(shards), opt["mode"],
                                    sw["order"], sw["dc_cover"])
        return (cfg[0], kind, plan.n_steps, plan.overlap_bins)

    def _apply_hw(self, sh: Shard, sw: dict) -> None:
        a, dev = sh.applied, sh.dev
        if a.get("sample_rate") != sw["sample_rate"]:
            dev.set_sample_rate(sw["sample_rate"])
        if a.get("gain", "x") != sw["gain"]:
            dev.set_gain(sw["gain"])
        if a.get("ppm") != sw["ppm"]:
            dev.set_ppm(sw["ppm"])
        if a.get("sample_rate") != sw["sample_rate"] or a.get("gain", "x") != sw["gain"] or a.get("ppm") != sw["ppm"]:
            sh.resume_at = sh.tap.total + int(0.3 * sw["sample_rate"])        # let the tuner/rate/gain change flush
        a.update(sample_rate=sw["sample_rate"], gain=sw["gain"], ppm=sw["ppm"])
        sh.live_pos = None

    def _attach(self, ctx, shards, cfg, tkey) -> None:
        for sh in shards:
            self._apply_hw(sh, cfg[2])
        ctx["shards"], ctx["tkey"] = shards, tkey
        ctx["cal_pending"] = True
        ctx["cal_t"] = 0.0

    def _build(self, shards, cfg, tkey) -> dict:
        _, _, sw, opt = cfg
        r = self.rng
        kind, plan, reason = choose_plan(r["start_hz"], r["stop_hz"], r["bin_hz"], sw["sample_rate"], len(shards),
                                         opt["mode"], sw["order"], sw["dc_cover"])
        for sh in shards:
            self._apply_hw(sh, sw)
        fs = float(sw["sample_rate"])
        n_dwell = dwell_samples(fs, plan.fft_size, sw["dwell_ms"])
        n_line = 0
        if kind == "live":
            hop = plan.fft_size // 2
            n_line = max(plan.fft_size + hop, int(fs / max(1.0, opt["live_hz"])) // hop * hop)
            n_dwell = n_line
        navg = effective_averages(n_dwell, plan.fft_size)
        self._info = {"fft_size": plan.fft_size, "usable_bins": plan.usable_bins, "navg": navg, "dwell_samples": n_dwell}
        self._learning = True
        self._noise_db = None
        self._last = None
        self._signals = []
        self._segments = []
        self._kind, self._mode_reason, self._active_plan = kind, reason, plan
        self._gaps = 0
        lh = max(1.0, opt["live_hz"])
        tracker = ActivityTracker(plan.start_hz, plan.bin_hz, plan.nbins, self.threshold_db,
                                  learn_sweeps=int(LIVE_LEARN_S * lh) if kind == "live" else 2,
                                  hold_sweeps=max(2, int(LIVE_HOLD_S * lh)) if kind == "live" else 2,
                                  heat_window=int(LIVE_HEAT_S * lh) if kind == "live" else 200)
        for sh in shards:
            sh.offset_auto = 0.0 if sh.offset_auto is None else sh.offset_auto
            sh.refresh_offset()
        return {"kind": kind, "plan": plan, "sw": sw, "ver": cfg[0], "fs": fs, "n_dwell": n_dwell, "n_line": n_line,
                "n_settle": int(sw["settle_ms"] * 1e-3 * fs), "an": StepAnalyzer(plan.fft_size, plan.usable_bins),
                "floor": NoiseFloor(plan.nbins, navg), "tracker": tracker, "sweeps": 0, "last_aux": 0.0,
                "shards": shards, "tkey": tkey, "cal_pending": len(shards) > 1, "cal_t": 0.0, "cal_n": 0}

    # ---- calibration
    def _calibrate(self, ctx, shards, stop) -> None:
        """Every receiver captures the same span at the same time: level offsets (median over bins) and ppm difference
        (position of the strongest carrier) relative to the primary."""
        self._cal_running = True
        self._cal_request = False
        plan, fs, an = ctx["plan"], ctx["fs"], ctx["an"]
        centre = float(plan.centres[plan.n_steps // 2])
        last = self._last
        if last is not None and len(last["db"]):                 # use the strongest signal seen so far as the carrier
            g = int(np.argmax(last["db"]))
            if last["db"][g] > np.median(last["db"]) + 15:
                centre = float(last["start"] + g * last["bin"] + 0.15 * fs)
        centre = min(max(centre, MIN_HZ + fs / 2), MAX_HZ - fs / 2)
        n_cal = max(ctx["n_dwell"], 1 << 16)
        res: dict[str, tuple] = {}

        def work(sh: Shard) -> None:
            try:
                sh.state = "calibrating"
                sh.dev.retune(centre)
                start = max(sh.tap.total + sh.tap.chunk + int(getattr(sh.dev, "retune_latency_samples", 0)) + ctx["n_settle"],
                            sh.resume_at)
                iq = sh.tap.read_at(start, n_cal, sh.stop)
                res[sh.id] = (an.process(iq), peak_offset_hz(iq, fs))
            except Exception as e:
                log.info("calibration of %s skipped: %s", sh.id, e)

        threads = [threading.Thread(target=work, args=(s,), name="sweep-cal", daemon=True) for s in shards]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        ref = res.get(shards[0].id)
        if ref is not None:
            for sh in shards[1:]:
                r = res.get(sh.id)
                if r is None:
                    continue
                sh.set_offset_auto(estimate_offset_db(r[0], ref[0]))
                if r[1] is not None and ref[1] is not None and abs(r[1][0] - ref[1][0]) < 20e3:
                    sh.ppm_diff = (r[1][0] - ref[1][0]) / centre * 1e6
                else:
                    sh.ppm_diff = None
        for sh in shards:
            sh.refresh_offset()
        ctx["cal_pending"] = False
        ctx["cal_t"] = time.monotonic()
        self._cal_t = time.time()
        self._cal_running = False
        self._loop.call_soon_threadsafe(self._broadcast_state)

    @staticmethod
    def _live_calibrate(ctx, run: SweepRun, shards: list[Shard]) -> None:
        """Live mode: neighbouring receivers share a few bins; their level difference chains the offsets."""
        plan = ctx["plan"]
        ov = plan.overlap_bins
        if ov < 2:
            return
        ctx["cal_n"] += 1
        alpha = max(0.05, 1.0 / ctx["cal_n"])
        o_prev = 0.0
        for i in range(1, min(len(shards), plan.n_steps)):
            a, b = run.raw.get(i - 1), run.raw.get(i)
            if a is None or b is None:
                return
            o = o_prev - estimate_offset_db(a[-ov:], b[:ov])
            sh = shards[i]
            sh.set_offset_auto(sh.offset_auto + alpha * (o - sh.offset_auto))
            o_prev = sh.offset_auto

    # ---- passes
    def _emit_partials(self, frames) -> None:
        self._loop.call_soon_threadsafe(self._deliver, frames, {}, None, None, [])

    def _check_abort(self, ctx, stop, run: SweepRun) -> bool:
        if stop.is_set() or self._paused or ctx["ver"] != self._cfg[0]:
            run.abort.set()
        return run.abort.is_set()

    def _fail(self, run: SweepRun, sh: Shard, e: Exception, stop) -> None:
        if not sh.stop.is_set() and not stop.is_set():
            sh.error = str(e) or type(e).__name__
            run.failed.append(sh)

    def _sweep_pass(self, ctx, shards, stop) -> SweepRun | None:
        plan = ctx["plan"]
        run = SweepRun(plan, shards, self._sweep_id + 1, self._emit_partials)
        self._run = run
        self._progress = 0.0
        t0 = time.monotonic()
        for sh in shards:
            sh.state = "sweeping"
        while not self._check_abort(ctx, stop, run) and run.remaining() > 0:
            live = [s for s in shards if not s.stop.is_set() and s.error is None]
            if not live:
                break
            threads = [threading.Thread(target=self._sweep_worker, args=(run, s, ctx, stop), name="sweep-shard", daemon=True)
                       for s in live]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        run.dur = time.monotonic() - t0
        self._progress = run.progress
        return run

    def _sweep_worker(self, run: SweepRun, sh: Shard, ctx, stop) -> None:
        plan, an, dev, tap = ctx["plan"], ctx["an"], sh.dev, sh.tap
        while True:
            if self._check_abort(ctx, stop, run) or sh.stop.is_set():
                return
            k = run.take(sh)
            if k is None:
                return
            t_a = time.monotonic()
            try:
                dev.retune(float(plan.centres[k]))
                # everything received so far (plus one drain chunk, plus what the hardware still had in flight at the old
                # frequency, plus the tuner settle time) is stale: read from an exact absolute sample position
                start = max(tap.total + tap.chunk + int(getattr(dev, "retune_latency_samples", 0)) + ctx["n_settle"],
                            sh.resume_at)
                iq = tap.read_at(start, ctx["n_dwell"], sh.stop)
            except Exception as e:
                run.give_back(sh, k)
                self._fail(run, sh, e, stop)
                return
            run.add(sh, k, an.process(iq))
            dt = (time.monotonic() - t_a) * 1000.0
            sh.step_ms = dt if sh.step_ms is None else 0.8 * sh.step_ms + 0.2 * dt
            sh.steps_done += 1
            if sh.primary:
                self._center_now = float(plan.centres[k])
            self._progress = run.progress

    def _live_pass(self, ctx, shards, stop) -> SweepRun | None:
        plan = ctx["plan"]
        used = shards[:plan.n_steps]
        run = SweepRun(plan, used, self._sweep_id + 1, self._emit_partials)
        run.q = [collections.deque() for _ in used]
        self._run = run
        t0 = time.monotonic()
        threads = []
        for i, sh in enumerate(used):
            sh.state = "live"
            threads.append(threading.Thread(target=self._live_worker, args=(run, sh, i, ctx, stop), name="sweep-live", daemon=True))
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        run.dur = time.monotonic() - t0
        return run

    def _live_worker(self, run: SweepRun, sh: Shard, k: int, ctx, stop) -> None:
        plan, tap, dev, n = ctx["plan"], sh.tap, sh.dev, ctx["n_line"]
        try:
            if self._check_abort(ctx, stop, run):
                return
            if sh.live_pos is None:                              # tune once; afterwards the stream is just read on
                dev.retune(float(plan.centres[k]))
                sh.live_pos = max(tap.total + tap.chunk + int(getattr(dev, "retune_latency_samples", 0)) + ctx["n_settle"],
                                  sh.resume_at)
                sh.live_k = k
            pos = sh.live_pos
            if tap.total - pos > 3 * n:                          # fell behind: skip ahead (a gap, counted)
                pos = tap.total - n
                self._gaps += 1
            t_a = time.monotonic()
            iq = tap.read_at(pos, n, sh.stop)
            sh.live_pos = pos + n
        except Exception as e:
            run.give_back(sh, k)
            self._fail(run, sh, e, stop)
            run.abort.set()
            return
        run.add(sh, k, ctx["an"].process(iq))
        sh.steps_done += 1
        sh.step_ms = (time.monotonic() - t_a) * 1000.0

    def _finish_pass(self, ctx, run: SweepRun) -> None:
        plan, loop = ctx["plan"], self._loop
        shards = run.shards
        if ctx["kind"] == "live":
            self._live_calibrate(ctx, run, shards)
        st = run.st
        sid = run.sid
        db = st.result()
        dur = run.dur
        self._sweep_id = sid
        self._sweep_ms = dur * 1000.0 if not self._sweep_ms else 0.6 * self._sweep_ms + 0.4 * dur * 1000.0
        self._step_ms = self._sweep_ms / max(1, plan.n_steps)
        self._center_now = float(plan.centres[0]) if ctx["kind"] == "live" else self._center_now
        self._segments = [{"start_hz": s["start_hz"], "stop_hz": s["stop_hz"],
                           "slot": shards[s["dev"]].id if 0 <= s["dev"] < len(shards) else None} for s in run.segments()]
        floor, tracker = ctx["floor"], ctx["tracker"]
        tracker.threshold_db = self.threshold_db
        if floor.t is not None and len(floor.t) == len(db):
            floor.update(db, tracker.active_mask)
        else:
            floor.update(db)
        fl = floor.floor_db
        alerts = tracker.update(db, fl, time.time())
        ctx["sweeps"] += 1
        self._learning = ctx["sweeps"] <= tracker.learn_sweeps
        self._noise_db = float(np.median(fl))
        self._last = {"start": plan.start_hz, "bin": plan.bin_hz, "db": db, "floor": fl, "active": tracker.active_mask}
        frames = [_W_HDR.pack(ord("W"), sid, plan.start_hz, plan.bin_hz, plan.nbins) + to_u8(db).tobytes()]
        aux: dict = {}
        signals = None
        now = time.monotonic()
        if now - ctx["last_aux"] >= AUX_PERIOD:
            ctx["last_aux"] = now
            aux["H"] = _H_HDR.pack(ord("H"), plan.start_hz, plan.bin_hz, plan.nbins) + tracker.heat_u8().tobytes()
            aux["N"] = _H_HDR.pack(ord("N"), plan.start_hz, plan.bin_hz, plan.nbins) + to_u8(fl).tobytes()
            signals = tracker.signals()
            self._signals = signals
        loop.call_soon_threadsafe(self._deliver, frames, aux, signals, sid, alerts[:MAX_ALERTS_PER_SWEEP])

    # ------------------------------------------------------------ event-loop side
    def _deliver(self, frames, aux, signals, sid, alerts) -> None:
        now = time.monotonic()
        msgs = []
        if signals is not None:
            msgs.append(_dumps({"type": "signals", "signals": signals}))
        for a in alerts:
            msgs.append(_dumps({"type": "alert", "signal": a}))
        for c in list(self.clients):
            c.lines.extend(frames)
            c.aux.update(aux)
            c.ctl.extend(msgs)
            if now - c.last_state >= STATE_PERIOD:
                c.last_state = now
                c.ctl.append(self._state_json())
            c.wake.set()
        if alerts and self.follow_auto:
            asyncio.ensure_future(self._auto_follow(alerts))

    def _on_cleared(self) -> None:
        self._broadcast(json.dumps({"type": "cleared"}))

    def _on_reader_error(self, dev, msg: str) -> None:
        if not self._running:
            return
        self.error = msg
        asyncio.ensure_future(self.deactivate())

    def _state(self) -> dict:
        dev, p, sw = self.device, self._active_plan, self.sw
        run = self._run
        n_rx = len(self.shards)
        steps_ms = [s.step_ms for s in self.shards if s.step_ms]
        single = p.n_steps * (sum(steps_ms) / len(steps_ms)) if steps_ms else None
        factor = single / self._sweep_ms if single and self._sweep_ms and self._kind == "sweep" else None
        r = self.rng
        return {"type": "state",
                "range": {"start_hz": p.start_hz, "stop_hz": p.stop_hz, "bin_hz": p.bin_hz,
                          "requested_bin_hz": r["bin_hz"]},
                "hardware": {"rates": rates.under(SAMPLE_RATES), "center_hz": self._center_now, "sample_rate": sw["sample_rate"], "gain": sw["gain"],
                             "ppm": sw["ppm"], "kind": getattr(dev, "kind", None) or "none",
                             "name": getattr(dev, "name", None) or "", "fft_size": p.fft_size,
                             "usable_bins": p.usable_bins},
                "sweeping": self._running and not self._paused, "paused": self._paused, "steps": p.n_steps,
                "bins": p.nbins, "sweep_ms": self._sweep_ms, "step_ms": self._step_ms,
                "sweeps_per_s": self._sweeps_per_s,
                "progress": (run.progress if run is not None and self._kind == "sweep" else self._progress),
                "noise_floor_db": self._noise_db,
                "threshold_db": self.threshold_db, "sweep_id": self._sweep_id, "learning": self._learning,
                "params": dict(sw), "navg": self._info.get("navg"), "dwell_samples": self._info.get("dwell_samples"),
                "usable_span_hz": p.usable_span_hz, "clients": len(self.clients), "error": self.error,
                "mode": {"kind": self._kind, "requested": self.opt["mode"], "reason": self._mode_reason,
                         "text": (self._mode_reason if self._kind == "live" else
                                  f"{n_rx} receiver{'s' if n_rx != 1 else ''} · {p.n_steps}-step sweep"),
                         "live_hz": self.opt["live_hz"]},
                "options": {"use_all": self.opt["use_all"], "max_devices": self.opt["max_devices"], "mode": self.opt["mode"]},
                "devices": [s.info() for s in self.shards], "segments": self._segments,
                "free_slots": len(self.manager.free_slots()) if self.manager is not None else 0,
                "speedup": {"single_sweep_ms": single, "factor": factor, "receivers": n_rx},
                "calibration": {"age_s": (time.time() - self._cal_t) if self._cal_t else None, "running": self._cal_running},
                "gaps": self._gaps, "listen": self.follow.info() if self.follow else None}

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

    # ------------------------------------------------------------ http / ws
    def subapp(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._index)
        app.router.add_get("/ws", self._ws)
        app.router.add_get("/api/status", self._api_status)
        app.router.add_get("/api/suggest", self._api_suggest)
        app.router.add_get("/api/export.csv", self._api_export)
        app.router.add_get("/api/signals.csv", self._api_signals)
        if STATIC_DIR.is_dir():
            app.router.add_static("/static/", STATIC_DIR, follow_symlinks=False)
        return app

    async def _index(self, request: web.Request):
        f = STATIC_DIR / "index.html"
        if not f.exists():
            return web.Response(status=503, text="UI files are missing (websdr/apps/sweep/static/index.html)")
        return web.FileResponse(f, headers={"Cache-Control": "no-cache"})

    async def _api_suggest(self, request: web.Request):
        """What could this frequency be, and which app opens it? ?freq=<Hz>[&bw=<Hz>][&duty=<%>]"""
        try:
            f = float(request.query["freq"])
            bw = float(request.query["bw"]) if request.query.get("bw") else None
            duty = float(request.query["duty"]) if request.query.get("duty") else None
        except (KeyError, ValueError):
            return web.json_response({"error": "freq (Hz) is required"}, status=400)
        sugs = suggest(f, bw, duty)
        return web.json_response({"suggestions": sugs, "ambiguous": is_ambiguous(sugs)})

    async def _api_status(self, request: web.Request):
        return web.json_response(_json_clean(self.status()))

    async def _api_export(self, request: web.Request):
        last = self._last
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["freq_hz", "power_db", "noise_floor_db", "active"])
        if last is not None:
            for i, (p, f, a) in enumerate(zip(last["db"], last["floor"], last["active"])):
                w.writerow([f"{last['start'] + i * last['bin']:.1f}", f"{p:.1f}", f"{f:.1f}", int(a)])
        return web.Response(text=out.getvalue(), content_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="sweep.csv"'})

    async def _api_signals(self, request: web.Request):
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["freq_hz", "bw_hz", "peak_db", "max_db", "snr_db", "duty_pct", "hits", "sweeps", "first_seen", "last_seen",
                    "active"])
        for s in sorted(self._signals, key=lambda s: s["freq_hz"]):
            w.writerow([s["freq_hz"], s["bw_hz"], s["peak_db"], s["max_db"], s["snr_db"], s["duty"], s["hits"], s["sweeps"],
                        time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(s["first_seen"])),
                        time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(s["last_seen"])), int(s["active"])])
        return web.Response(text=out.getvalue(), content_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="signals.csv"'})

    async def _sender(self, c: Client) -> None:
        ws = c.ws
        try:
            while True:
                await c.wake.wait()
                c.wake.clear()
                while c.ctl or c.lines or c.aux or c.audio:
                    if c.ctl:
                        await ws.send_str(c.ctl.popleft())
                    if c.lines:
                        await ws.send_bytes(c.lines.popleft())
                    if c.audio:
                        await ws.send_bytes(c.audio.popleft())
                    if c.aux:
                        for k in list(c.aux):
                            await ws.send_bytes(c.aux.pop(k))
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
            if self._signals:
                c.ctl.append(_dumps({"type": "signals", "signals": self._signals}))
            c.ctl.append(_dumps(self._listen_msg()))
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
        if kind == "range":
            self._set_range({k: msg[k] for k in ("start_hz", "stop_hz", "bin_hz")})
            self._signals = []
            self._broadcast_state()
            await self._rebalance()
        elif kind == "sweep":
            self._set_sweep(msg)
            self._broadcast_state()
            await self._rebalance()
        elif kind == "devices":
            self._set_devices(msg)
            self._broadcast_state()
            await self._rebalance(force=True)
        elif kind == "calibrate":
            self._cal_request = True
        elif kind == "calibration":
            sh = next((s for s in self.shards if s.id == msg.get("slot")), None)
            if sh is None:
                raise ValueError("unknown receiver")
            v = msg.get("offset_db")
            sh.offset_manual = None if v is None else max(-60.0, min(60.0, float(v)))
            sh.refresh_offset()
            self._broadcast_state()
        elif kind == "listen":
            await self._start_follow(float(msg["freq_hz"]), msg.get("mode"), msg.get("bandwidth_hz"))
            c.want_audio = bool(msg.get("audio", True))
        elif kind == "unlisten":
            await self._stop_follow("detenido")
        elif kind == "follow":
            self.follow_auto = bool(msg.get("auto"))
            self._push_listen()
        elif kind == "squelch":
            v = msg.get("db")
            self.follow_squelch = None if v is None else float(v)
            if self.follow:
                self.follow.set_squelch(self.follow_squelch)
            self._push_listen()
        elif kind == "audio":
            c.want_audio = bool(msg.get("enabled"))
            if not c.want_audio:
                c.audio.clear()
        elif kind == "threshold":
            db = float(msg["db"])
            if not 1.0 <= db <= 40.0:
                raise ValueError("threshold db must be 1..40")
            self.threshold_db = db
            self._broadcast_state()
        elif kind == "pause":
            self._paused = True
            self._broadcast_state()
        elif kind == "resume":
            self._paused = False
            if not self._running:
                await self.activate()
            self._broadcast_state()
        elif kind == "reset":
            self._reset_flag = True
            self._signals = []
            self._broadcast(json.dumps({"type": "cleared"}))
            self._broadcast(_dumps({"type": "signals", "signals": []}))
        else:
            raise ValueError(f"unknown message type {kind!r}")

    async def shutdown(self) -> None:
        for c in list(self.clients):
            await c.ws.close()
        await self.deactivate()
