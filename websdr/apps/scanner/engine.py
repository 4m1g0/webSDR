"""Scan engine: receiver units, the scan loop (channel list or sweep-based discovery) and the per-transmission sessions
(demodulate -> squelch/hang -> WAV -> log row -> transcription queue).

Timing uses the *sample clock* of each receiver (``Unit.clock()`` = position of the last sample read / sample rate),
which equals wall time on real hardware and lets tests run faster than real time.

Retuning follows the analyzer: a continuous `StreamTap` drains the device and after a retune everything received up to
``total + chunk + latency + settle`` is stale, so the next read starts at that absolute position.  One retune measures
every channel inside the window at once (`ChannelMeter`).  With extra receivers one keeps scanning while the others
follow the hits."""
from __future__ import annotations

import logging
import struct
import threading
import time
import uuid

import numpy as np

from ...device import DeviceError
from ..sweep.classify import suggest
from ..sweep.dsp import ActivityTracker, NoiseFloor, StepAnalyzer, Stitcher, SweepPlan, dwell_samples
from ..sweep.engine import StreamTap
from . import channels as chmod
from .channels import Channel
from .dsp import AudioDownsampler, ChannelDemodulator, ChannelMeter, detect_ctcss
from .logic import Gate, ScanLogic, Window, meter_bw, meter_shift
from .store import LogStore, WavWriter
from .stt import Job

log = logging.getLogger("websdr.scanner.engine")

SETTLE_S = 0.010
SESSION_CHUNK_S = 0.05
SPECTRUM_PERIOD = 0.16
CARRIER_ONLY_S = 5.0                 # open this long with (almost) no audio = unmodulated carrier
CARRIER_ONLY_RMS = 0.004
FOLLOW_OFFSET_FRAC = 0.2             # an extra receiver tunes this fraction of the rate below the channel
A_HDR = struct.Struct("<BIB")


class Unit:
    """One opened receiver with its drain thread."""

    def __init__(self, slot, dev, sample_rate: float, primary: bool, keep_s: float = 8.0) -> None:
        self.slot, self.dev, self.primary = slot, dev, primary
        self.id = getattr(slot, "id", "dev")
        self.fs = float(sample_rate)
        self.tap = StreamTap(dev, chunk=32768, keep_s=keep_s)
        self.stop = threading.Event()
        self.keep = int(keep_s * self.fs)
        self.center = float(dev.center_hz)
        self.pos = 0
        self.busy = False
        self.dead = False
        self.error: str | None = None
        self.overruns = 0
        self.retunes = 0
        self.last_info = ""

    def clock(self) -> float:
        return self.pos / self.fs

    def tune(self, center_hz: float) -> None:
        self.dev.retune(float(center_hz))
        self.center = float(center_hz)
        self.retunes += 1
        self.pos = (self.tap.total + self.tap.chunk + int(getattr(self.dev, "retune_latency_samples", 0))
                    + int(SETTLE_S * self.fs))

    def read(self, n: int) -> np.ndarray:
        if self.pos < self.tap.total - int(self.keep * 0.9):          # fell behind the retained history: skip ahead
            self.pos = self.tap.total - n
            self.overruns += 1
        try:
            x = self.tap.read_at(self.pos, n, self.stop)
        except DeviceError as e:
            if "dropped" in str(e):
                self.pos = self.tap.total
                self.overruns += 1
                x = self.tap.read_at(self.pos, n, self.stop)
            else:
                raise
        self.pos += n
        return x

    def close(self) -> None:
        self.stop.set()
        self.tap.stop()
        try:
            self.dev.close()
        except Exception:
            pass
        self.tap.join(3.0)

    def info(self) -> dict:
        return {"slot": self.id, "name": getattr(self.dev, "name", ""), "role": "scan" if self.primary else "follow",
                "busy": self.busy, "dead": self.dead, "center_hz": self.center, "retunes": self.retunes,
                "overruns": self.overruns, "error": self.error}


class Stop(Exception):
    pass


class ScanEngine:
    def __init__(self, cfg: dict, store: LogStore, stt=None, emit=None, on_spectrum=None, on_audio=None,
                 wall=time.time) -> None:
        self.cfg = cfg
        self.store, self.stt = store, stt
        self.emit = emit or (lambda ev: None)
        self.on_spectrum, self.on_audio = on_spectrum, on_audio
        self.wall = wall
        self.stop_evt = threading.Event()
        self.units: list[Unit] = []
        self.lock = threading.RLock()
        self.logic: ScanLogic | None = None
        self.meter: ChannelMeter | None = None
        self._reconf = True
        self.sessions: dict[str, dict] = {}
        self.threads: list[threading.Thread] = []
        self.monitor = False
        self.monitor_uid: str | None = None
        self.counters = {"hits": 0, "tx": 0, "discarded": 0, "windows": 0, "sweeps": 0}
        self.scan = {"center_hz": None, "window": 0, "windows": 0, "channels": 0, "cycle": 0, "snr_max": None, "paused": False}
        self.paused = False
        self.skip_uids: set[str] = set()      # sessions the user asked to leave now (the "Skip" button)
        self.error: str | None = None
        self._t_spec = 0.0
        self._rate_t, self._rate_n, self.windows_per_s = time.monotonic(), 0, 0.0
        self._last_purge = 0.0
        self._plans: list[dict] = []
        self._plan_i = 0

    # ---------------------------------------------------------------- configuration / units
    def configure(self, cfg: dict) -> None:
        self.cfg = cfg
        self._reconf = True

    def set_primary(self, unit: Unit) -> None:
        with self.lock:
            self.units = [u for u in self.units if not u.primary] + [unit]
            self.units.sort(key=lambda u: not u.primary)

    def add_extra(self, unit: Unit) -> None:
        with self.lock:
            self.units.append(unit)

    def remove_unit(self, unit: Unit) -> None:
        unit.dead = True
        unit.stop.set()
        with self.lock:
            if unit in self.units:
                self.units.remove(unit)

    @property
    def primary(self) -> Unit | None:
        for u in self.units:
            if u.primary and not u.dead:
                return u
        return None

    def _free_extra(self) -> Unit | None:
        with self.lock:
            for u in self.units:
                if not u.primary and not u.busy and not u.dead:
                    u.busy = True
                    return u
        return None

    # ---------------------------------------------------------------- main loop (primary receiver thread)
    def run(self) -> None:
        try:
            while not self.stop_evt.is_set():
                u = self.primary
                if u is None:
                    time.sleep(0.1)
                    continue
                if self._reconf:
                    self._rebuild(u)
                if self.paused or self.logic is None or (not self.logic.windows and not self._plans):
                    self.scan["paused"] = self.paused
                    try:
                        u.read(int(0.1 * u.fs))                # keep draining at real time
                    except Exception:
                        time.sleep(0.1)
                    continue
                if self.cfg["scan_mode"] == "discover":
                    self._discover_step(u)
                else:
                    self._list_step(u)
                self._maintenance()
        except Stop:
            pass
        except DeviceError as e:
            if not self.stop_evt.is_set():
                self.error = str(e) or "receiver error"
                log.warning("scan loop stopped: %s", self.error)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            log.exception("scan loop crashed")

    def _rebuild(self, u: Unit) -> None:
        self._reconf = False
        cfg = self.cfg
        self.meter = ChannelMeter(u.fs)
        chans = chmod.expand(cfg)
        old = self.logic
        self.logic = ScanLogic(chans, u.fs, cfg["open_db"], cfg["priority_period_s"], cfg.get("lockout", []))
        if old is not None:                                  # keep the temporary lock-outs across a reconfiguration
            self.logic.temp_lock = old.temp_lock
            self.logic.busy = old.busy
        self._plans = []
        if cfg["scan_mode"] == "discover":
            self._build_discovery(u)
        self.scan.update(windows=len(self.logic.windows), channels=len(chans), window=0, cycle=0)

    def _maintenance(self) -> None:
        now = time.monotonic()
        self._rate_n += 1
        if now - self._rate_t >= 2.0:
            self.windows_per_s = self._rate_n / (now - self._rate_t)
            self._rate_t, self._rate_n = now, 0
        if now - self._last_purge > 600:
            self._last_purge = now
            self.purge()

    def purge(self) -> int:
        r = self.cfg.get("retention", {})
        try:
            return self.store.purge(r.get("days", 0), r.get("max_gb", 0) * 1e9)
        except Exception:
            log.exception("retention purge failed")
            return 0

    # ---------------------------------------------------------------- list scan
    def _list_step(self, u: Unit) -> None:
        lg, meter = self.logic, self.meter
        now = u.clock()
        w = lg.next_window(now)
        if w is None:
            time.sleep(0.1)
            return
        if abs(u.center - w.center_hz) > 1.0 or u.retunes == 0:
            u.tune(w.center_hz)
        x = u.read(meter.window_samples())
        snrs, powers, usable = meter.measure(x, w.meter_offsets(), w.meter_bws())
        self.counters["windows"] += 1
        self.scan.update(center_hz=w.center_hz, window=w.index, cycle=lg.cycles, snr_max=round(max(snrs), 1) if snrs else None,
                         freq_lo=w.channels[0].freq_hz, freq_hi=w.channels[-1].freq_hz)
        self._spectrum(meter, usable, w.center_hz)
        hit = lg.pick_hit(w, snrs, u.clock())
        if hit is not None:
            self._on_hit(u, hit[0], hit[1], w)

    # ---------------------------------------------------------------- discovery
    def _build_discovery(self, u: Unit) -> None:
        for r in self.cfg["ranges"]:
            if not r.get("enabled", True) or r["mode"] == "wfm" and not self.cfg.get("allow_wfm"):
                continue
            try:
                plan = SweepPlan(r["start_hz"] - r["step_hz"], r["stop_hz"] + r["step_hz"], 2000.0, u.fs, usable_frac=0.75, dc_cover=True)
            except ValueError:
                continue
            nav = max(1.0, dwell_samples(u.fs, plan.fft_size, 20.0) / (plan.fft_size / 2) / 1.5)
            self._plans.append({"range": r, "plan": plan, "an": StepAnalyzer(plan.fft_size, plan.usable_bins),
                                "st": Stitcher(plan), "nf": NoiseFloor(plan.nbins, navg=nav),
                                "tr": ActivityTracker(plan.start_hz, plan.bin_hz, plan.nbins, threshold_db=max(6.0, self.cfg["open_db"] - 1.0)),
                                "n": dwell_samples(u.fs, plan.fft_size, 20.0), "sweeps": 0})
        self._plan_i = 0

    def _discover_step(self, u: Unit) -> None:
        if not self._plans:
            time.sleep(0.2)
            return
        P = self._plans[self._plan_i % len(self._plans)]
        plan, st = P["plan"], P["st"]
        st.reset()
        usable = None
        for k in plan.step_order:
            if self.stop_evt.is_set() or self._reconf or self.paused:
                return
            u.tune(float(plan.centres[k]))
            x = u.read(P["n"])
            usable = P["an"].process(x)
            st.add(int(k), usable)
            self.counters["windows"] += 1
            self.scan.update(center_hz=float(plan.centres[k]), window=int(k), windows=int(plan.n_steps),
                             freq_lo=P["range"]["start_hz"], freq_hi=P["range"]["stop_hz"])
            self._spectrum(self.meter, usable, float(plan.centres[k]), bin_hz=plan.bin_hz)
        db = st.result()
        P["nf"].update(db, P["tr"].active_mask if P["tr"].active_mask.shape == db.shape else None)
        P["sweeps"] += 1
        self.counters["sweeps"] += 1
        self.scan["cycle"] = self.counters["sweeps"]
        now = u.clock()
        P["tr"].update(db, P["nf"].floor_db, now)
        self._plan_i += 1
        if P["sweeps"] <= 4:
            return
        r, best = P["range"], None
        for s in P["tr"].signals():
            if not s["active"] or s["snr_db"] < self.cfg["open_db"]:
                continue
            f = chmod.snap(s["freq_hz"], r["step_hz"], r["start_hz"])
            if self.logic.is_locked(f, now) or self.logic._match(f, self.logic.busy):
                continue
            mode, bw = self._classify(f, s["bw_hz"], r)
            if mode is None:
                continue
            if best is None or s["snr_db"] > best[1]:
                best = (Channel(int(f), mode, bw, r.get("label", "")), s["snr_db"])
        if best is not None:
            P["tr"].reset()
            self._on_hit(u, best[0], best[1], None)

    def _classify(self, f: float, bw_hz: float, r: dict) -> tuple[str | None, float]:
        """Mode of a discovered signal: the range's, unless the analyzer's classifier is sure of another narrow mode."""
        mode, bw = r["mode"], float(r["bw_hz"])
        sugs = [s for s in suggest(f, bw_hz) if s.get("mode") in ("nfm", "am", "wfm") and s["score"] >= 0.6]
        if sugs and r.get("id") is None and not r.get("label"):
            mode = sugs[0]["mode"]
            bw = chmod.DEFAULT_BW[mode]
        if mode == "wfm" and not self.cfg.get("allow_wfm"):
            return None, bw
        if mode == "nfm" and bw_hz >= 18e3:
            bw = max(bw, 25000.0)
        return mode, bw

    # ---------------------------------------------------------------- hits
    def _spectrum(self, meter: ChannelMeter, usable, center_hz: float, bin_hz: float | None = None) -> None:
        now = time.monotonic()
        if self.on_spectrum is None or now - self._t_spec < SPECTRUM_PERIOD:
            return
        self._t_spec = now
        u8 = meter.spectrum_u8(usable)
        span = (bin_hz or meter.bin_hz) * len(usable)
        self.on_spectrum(center_hz, span / len(u8), u8)

    def _on_hit(self, u: Unit, ch: Channel, snr: float, window: Window | None) -> None:
        self.counters["hits"] += 1
        extra = self._free_extra()
        if extra is not None:
            self.logic.set_busy(ch.freq_hz, True)
            t = threading.Thread(target=self._follow_thread, args=(extra, ch, snr), name="scanner-follow", daemon=True)
            self.threads = [x for x in self.threads if x.is_alive()] + [t]
            t.start()
            return
        nxt = (ch, snr, window)
        while nxt is not None and not self.stop_evt.is_set():
            ch2, snr2, w2 = nxt
            self.logic.set_busy(ch2.freq_hz, True)
            try:
                s = Session(self, u, ch2, snr2, w2)
                nxt = s.run()
            finally:
                self.logic.set_busy(ch2.freq_hz, False)
        # the receiver stays where it is: the next window retunes if needed

    def _follow_thread(self, u: Unit, ch: Channel, snr: float) -> None:
        try:
            Session(self, u, ch, snr, None).run()
        except Stop:
            pass
        except Exception as e:
            u.error = f"{type(e).__name__}: {e}"
            log.warning("follow receiver %s: %s", u.id, u.error)
            if isinstance(e, DeviceError):
                u.dead = True
        finally:
            self.logic.set_busy(ch.freq_hz, False)
            u.busy = False

    # ---------------------------------------------------------------- priority probe (primary receiver, in a hang time)
    def priority_probe(self, u: Unit, back_center: float, current: Channel) -> tuple[Channel, float, Window] | None:
        lg = self.logic
        for pw in lg.pri_windows:
            if current.freq_hz in [c.freq_hz for c in pw.channels]:
                continue
            u.tune(pw.center_hz)
            x = u.read(self.meter.window_samples())
            snrs, _, _ = self.meter.measure(x, pw.meter_offsets(), pw.meter_bws())
            hit = lg.pick_hit(pw, snrs, u.clock())
            if hit is not None:
                return hit[0], hit[1], pw
        if abs(u.center - back_center) > 1.0:
            u.tune(back_center)
        return None

    # ---------------------------------------------------------------- state for the UI
    def snapshot(self) -> dict:
        with self.lock:
            units = [u.info() for u in self.units]
        return {"scan": dict(self.scan), "counters": dict(self.counters), "sessions": list(self.sessions.values()),
                "windows_per_s": round(self.windows_per_s, 1), "units": units, "paused": self.paused, "error": self.error,
                "mode": self.cfg.get("scan_mode"),
                "lockout": sorted(self.logic.lockout) if self.logic else [],
                "temp_lockout": sorted(self.logic.temp_lock) if self.logic else []}

    def stop(self) -> None:
        self.stop_evt.set()
        for u in list(self.units):
            u.stop.set()


SKIP_LOCK_S = 30.0


class Session:
    """One transmission on one receiver, from the hit to the log row."""

    def __init__(self, eng: ScanEngine, unit: Unit, ch: Channel, snr: float, window: Window | None) -> None:
        self.eng, self.u, self.ch, self.snr0, self.win = eng, unit, ch, snr, window
        self.uid = uuid.uuid4().hex[:8]
        self.info = {"uid": self.uid, "freq_hz": ch.freq_hz, "mode": ch.mode, "label": ch.label, "receiver": unit.id,
                     "state": "open", "snr_db": round(snr, 1), "elapsed": 0.0, "priority": ch.priority}

    def run(self):
        """Listen until the transmission ends.  Returns ``(channel, snr, window)`` of a priority channel to switch to, or None."""
        eng, u, ch, cfg = self.eng, self.u, self.ch, self.eng.cfg
        fs = u.fs
        inplace = self.win is not None and u.primary
        if inplace and abs(u.center - self.win.center_hz) < 1.0:
            offs = self.win.offsets()
            moffs = self.win.meter_offsets()
            bws = self.win.meter_bws()
            idx = [c.freq_hz for c in self.win.channels].index(ch.freq_hz)
            back_center = self.win.center_hz
        else:
            u.tune(ch.freq_hz - FOLLOW_OFFSET_FRAC * fs)
            offs, bws, idx = [ch.freq_hz - u.center], [meter_bw(ch)], 0
            moffs = [offs[0] + meter_shift(ch)]
            back_center = u.center
            inplace = False
        offset = offs[idx]
        demod = ChannelDemodulator(fs, ch.mode, offset, ch.bw_hz, None, 50.0)
        demod.set_rds(False)
        ds = AudioDownsampler(int(cfg.get("wav_rate", 16000)), highpass_hz=250.0)
        rate = ds.rate
        gate = Gate(u.clock(), cfg["close_db"], cfg["hang_s"], cfg["max_tx_s"], cfg.get("drop_db", 0.0))
        chunk = int(SESSION_CHUNK_S * fs)
        t_wall = eng.wall()
        path = eng.store.new_path(t_wall, ch.freq_hz, ch.mode)
        wav = WavWriter(path, rate)
        eng.sessions[self.uid] = self.info
        eng.emit({"type": "tx_start", **self.info, "t": t_wall})
        if eng.monitor_uid is None or not any(s["uid"] == eng.monitor_uid for s in eng.sessions.values()):
            eng.monitor_uid = self.uid
        hang_n, sq_sum, sq_n, pw_sum, nopen = 0, 0.0, 0, 0.0, 0
        audio_keep: list[np.ndarray] = []
        keep_n = 0
        energy, e_n = 0.0, 0
        next_session = None
        last_prio = u.clock()
        discard = ""
        skipped = False
        try:
            while not eng.stop_evt.is_set() and not u.stop.is_set():
                x = u.read(chunk)
                now = u.clock()
                snrs, powers, usable = eng.meter.measure(x, moffs, bws)
                snr, pw = snrs[idx], powers[idx]
                audio = demod.process(x)
                if audio.ndim > 1:
                    audio = audio.mean(axis=1)
                state = gate.update(now, snr)
                if state != "end" and self.uid in eng.skip_uids:
                    eng.skip_uids.discard(self.uid)
                    gate.state, gate.reason, state = "end", "skipped", "end"
                    skipped = True
                y = ds.process(audio)
                if state == "open":
                    if hang_n:
                        wav.write(np.zeros(hang_n, dtype="<i2"))
                        hang_n = 0
                    wav.write(y)
                    sq_sum += snr
                    pw_sum += pw
                    sq_n += 1
                    nopen += 1
                    if len(y):
                        energy += float(np.square(y.astype(np.float32) / 32768.0).sum())
                        e_n += len(y)
                    if keep_n < 48000 * 4:
                        audio_keep.append(audio)
                        keep_n += len(audio)
                    if eng.monitor and eng.on_audio is not None and eng.monitor_uid == self.uid and len(y):
                        eng.on_audio(A_HDR.pack(ord("A"), rate, 1) + y.tobytes())
                    if gate.last_open - gate.start >= CARRIER_ONLY_S and e_n and (energy / e_n) ** 0.5 < CARRIER_ONLY_RMS:
                        gate.state, gate.reason = "end", "carrier without audio"
                        discard = "carrier without audio"
                        state = "end"
                elif state == "hang":
                    hang_n += len(y)
                self.info.update(state=state, snr_db=round(snr, 1), elapsed=round(now - gate.start, 1),
                                 level_db=round(pw, 1))
                if state == "end":
                    break
                if inplace and state == "hang":
                    # priority channels: free when they are inside this window, a retune away otherwise
                    hit = eng.logic.priority_hit(self.win, snrs, now, ch)
                    if hit is not None:
                        gate.reason = "priority channel"
                        next_session = (hit[0], hit[1], self.win)
                        break
                    if now - last_prio >= cfg["priority_period_s"] and eng.logic.pri_windows and not ch.priority:
                        last_prio = now
                        h = eng.priority_probe(u, back_center, ch)
                        if h is not None:
                            gate.reason = "priority channel"
                            next_session = (h[0], h[1], h[2])
                            break
                if u.primary:
                    eng._spectrum(eng.meter, usable, u.center)
        finally:
            eng.sessions.pop(self.uid, None)
            if eng.monitor_uid == self.uid:
                eng.monitor_uid = None
        wav.close()
        dur = wav.seconds
        open_s = nopen * SESSION_CHUNK_S
        if skipped:
            eng.logic.lock_temporarily(ch.freq_hz, u.clock(), SKIP_LOCK_S)      # do not reopen on the same carrier at once
        if gate.reason == "max duration":
            eng.logic.lock_temporarily(ch.freq_hz, u.clock(), cfg["temp_lockout_s"])
        if discard:
            eng.logic.lock_temporarily(ch.freq_hz, u.clock(), max(cfg["temp_lockout_s"], 120.0))
        if not discard and open_s < cfg["min_tx_s"]:
            discard = f"shorter than {cfg['min_tx_s']:g} s"
        if eng.stop_evt.is_set() and not discard and open_s < cfg["min_tx_s"]:
            discard = "stopped"
        if discard:
            wav.abort()
            eng.counters["discarded"] += 1
            eng.emit({"type": "tx_discard", "uid": self.uid, "freq_hz": ch.freq_hz, "reason": discard})
            return next_session
        ctcss = None
        if cfg.get("ctcss", True) and audio_keep:
            try:
                ctcss = detect_ctcss(np.concatenate(audio_keep))
            except Exception:
                ctcss = None
        size = path.stat().st_size if path.exists() else 0
        row = eng.store.add(t_start=t_wall, t_end=t_wall + dur, freq_hz=ch.freq_hz, mode=ch.mode, label=ch.label, source="scan",
                            receiver=u.id, duration_s=round(dur, 2), snr_db=round(sq_sum / max(1, sq_n), 1),
                            level_db=round(pw_sum / max(1, sq_n), 1), ctcss_hz=ctcss, rate=rate, path=eng.store.rel(path),
                            bytes=size, stt_status="pending", extra={"band": ch.band or "custom"})
        eng.counters["tx"] += 1
        eng.emit({"type": "tx_end", "uid": self.uid, "row": row, "reason": gate.reason})
        if eng.stt is not None:
            eng.stt.submit(Job(row["id"], str(path), rate, dur))
        return next_session
