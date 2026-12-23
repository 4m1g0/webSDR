"""Transmit app (HackRF One / Pro): signal generator and IQ file player behind the confirmation gate.

Nothing transmits when the page loads: a transmission starts only with ``POST /api/start``.  It leases a HackRF slot through the
``DeviceManager`` (half-duplex: the slot is exclusive while on the air) and is stopped by ``POST /api/stop``, by the app being
deactivated and by the lease being revoked.  Every start goes through :class:`~.gate.Gate`.

HTTP (all under ``/tx/``):
  ``GET  /api/status``      slots, settings, current transmission, presets (polled by the UI)
  ``GET/POST /api/settings`` {licence, callsign}
  ``POST /api/gate``        what a start request would need (same body as start; nothing is started)
  ``POST /api/start``       {function: carrier|tone|fm|sweep|file, freq_hz, tx_gain, amp, level_dbfs, duration_s, ..., ack:{legislation,
                            gnss_conducted}, device?, take_over?}
  ``POST /api/stop``        always works, idempotent
  ``GET  /api/log``, ``GET /api/log.csv``
  ``GET/POST /api/files``, ``DELETE /api/files/{name}``   IQ / WAV files uploaded into the data directory
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import unquote

from aiohttp import web

from ...device import DeviceError
from ...tx_backend import DemoTransmitter, HackRfTransmitter, TxError
from ..base import SdrApp
from . import gate as gatemod
from .capture import Capture
from .gate import Gate, GateError, Settings
from .library import BPS, IQ_EXT, Library, LibraryError, read_sidecar, unzip_iq
from .sources import DEFAULT_RATE, EXTENSIONS, FileSource, FmSource, ReplaySource, SweepSource, ToneSource, replay_rate
from .txlog import TxLog

log = logging.getLogger("websdr.tx")

STATIC_DIR = Path(__file__).parent / "static"
MAX_UPLOAD = 4 * 1024 ** 3
FUNCTIONS = ("carrier", "tone", "fm", "sweep", "file", "replay")
PRESETS = {
    "gnss_l1": {"title": "GNSS L1 simulation", "freq_hz": 1575.42e6, "sample_rate": 2_600_000, "tx_gain": 0, "amp": False,
                "loop": True, "format": "cs8",
                "warning": gatemod.GNSS_WARNING + " Generate the file with an external simulator (for example gps-sdr-sim) "
                           "and connect the HackRF to the receiver under test with a cable and an attenuator."},
}


def default_dir(demo: bool = False) -> Path:
    base = Path(os.environ.get("WEBSDR_TX_DIR") or (Path.home() / ".local" / "share" / "websdr" / "tx"))
    return base / "demo" if demo else base


def _num(req: dict, key: str, default, lo: float, hi: float, what: str | None = None):
    v = req.get(key, default)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f"{what or key} must be a number")
    if not lo <= v <= hi:
        raise ValueError(f"{what or key} must be between {lo:g} and {hi:g}")
    return v


class Plan:
    def __init__(self, function, source, freq_hz, tx_gain, amp, params) -> None:
        self.function, self.source, self.freq_hz, self.tx_gain, self.amp, self.params = function, source, freq_hz, tx_gain, amp, params
        self.notes: list[str] = []
        self.lo_hz = freq_hz + source.lo_offset_hz
        self.hi_hz = freq_hz + source.hi_offset_hz


class TxApp(SdrApp):
    id = "tx"
    title = "Transmit"
    icon = "📡"
    description = "HackRF transmit: signal generator and IQ file player (explicit confirmations, local log)"

    def __init__(self, manager, demo: bool = False, data_dir=None, realtime: bool = True, **opts) -> None:
        super().__init__(manager, **opts)
        self.demo, self.realtime = demo, realtime
        self.data_dir = Path(data_dir) if data_dir else default_dir(demo)
        self.iq_dir = self.data_dir / "iq"
        self.settings = Settings(self.data_dir / "settings.json")
        self.gate = Gate(self.settings)
        self.log = TxLog(self.data_dir / "transmissions.jsonl")
        self.library = Library(self.data_dir / "library")
        self.tmp_dir = self.data_dir / "tmp"
        self._cap: Capture | None = None
        self._last_cap: dict | None = None
        self.eligible_kinds = ("hackrf", "synthetic") if demo else ("hackrf",)
        self._cur: dict | None = None
        self._last: dict | None = None
        self._epoch = 0
        self._starting = False
        self._loop: asyncio.AbstractEventLoop | None = None

    def make_instance(self, n: int):
        raise NotImplementedError("one transmitter app only")

    # ------------------------------------------------------------ SdrApp
    async def activate(self, **_ignored) -> None:
        """Nothing to start: transmitting needs an explicit start request (the lease is taken then)."""
        self._loop = asyncio.get_running_loop()

    async def deactivate(self) -> None:
        await self._halt("app deactivated or receiver taken by another app")

    def status(self) -> dict:
        cur = self._cur
        cap = self._cap
        return {"running": cur is not None or (cap is not None and cap.running), "tx": self._tx_info(cur),
                "capture": cap.info() if cap is not None and cap.running else None, "last_capture": self._last_cap, "last": self._last, "demo": self.demo,
                "tool": self.demo or HackRfTransmitter.available(), "slots": self._slots(), "capture_slots": self._capture_slots(),
                "settings": dict(self.settings.data), "session_bands": self.gate.session_bands(),
                "presets": PRESETS, "functions": FUNCTIONS, "formats": sorted(set(EXTENSIONS.values())),
                "data_dir": str(self.data_dir)}

    def _tx_info(self, cur) -> dict | None:
        if cur is None:
            return None
        st = cur["tx"].status()
        info = {"id": cur["id"], "function": cur["function"], "freq_hz": cur["freq_hz"], "params": cur["params"],
                "device": cur["device"], "started": st["started"], "elapsed_s": st["elapsed_s"], "samples_sent": st["samples_sent"],
                "on_air": st["on_air"], "demo": isinstance(cur["tx"], DemoTransmitter)}
        if isinstance(cur["tx"], DemoTransmitter):
            info["record"] = dict(cur["tx"].record)
        return info

    def _capture_slots(self) -> list[dict]:
        out = []
        for s in self.manager.slots:
            owner = getattr(s.lease.app, "id", None) if s.lease else None
            out.append({"id": s.id, "name": s.name, "kind": s.kind, "present": s.present, "owner": owner,
                        "state": "mine" if owner == self.id else "busy" if owner else "free" if s.present else "absent"})
        return out

    def _slots(self) -> list[dict]:
        out = []
        for s in self.manager.slots:
            if s.kind not in self.eligible_kinds:
                continue
            owner = getattr(s.lease.app, "id", None) if s.lease else None
            out.append({"id": s.id, "name": s.name, "kind": s.kind, "present": s.present, "owner": owner,
                        "state": "mine" if owner == self.id else "busy" if owner else "free" if s.present else "absent"})
        return out

    # ------------------------------------------------------------ requests -> plan
    def _resolve(self, name, what: str) -> str:
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{what} is required")
        if "/" in name or name.startswith("~"):
            return str(Path(name).expanduser())
        p = self.iq_dir / _safe_name(name)
        if not p.is_file():
            raise ValueError(f"no uploaded file named {name!r}")
        return str(p)

    def plan(self, req: dict) -> Plan:
        fn = req.get("function")
        if fn not in FUNCTIONS:
            raise ValueError(f"function must be one of {', '.join(FUNCTIONS)}")
        preset = PRESETS.get(req.get("preset")) if req.get("preset") else None
        if req.get("preset") and preset is None:
            raise ValueError("unknown preset")
        if preset and fn != "file":
            raise ValueError("presets belong to the file player")
        pd = preset or {}
        if fn == "replay":
            return self._plan_replay(req)
        freq = _num(req, "freq_hz", pd.get("freq_hz"), 1e6, 6e9, "frequency")
        if freq is None:
            raise ValueError("frequency is required")
        gain = int(_num(req, "tx_gain", pd.get("tx_gain", 0), 0, 47, "TX gain"))
        amp = req.get("amp", pd.get("amp", False))
        if not isinstance(amp, bool):
            raise ValueError("amp must be true or false")
        level = _num(req, "level_dbfs", -6.0, -60.0, 0.0, "level")
        dur = _num(req, "duration_s", None, 0.1, 86400 * 7, "duration")
        rate = int(_num(req, "sample_rate", pd.get("sample_rate", DEFAULT_RATE), 2e6, 20e6, "sample rate"))
        params: dict = {"tx_gain": gain, "amp": amp, "sample_rate": rate, "duration_s": dur}
        if fn == "file":
            path = self._resolve(req.get("file"), "file")
            fmt = req.get("format") or pd.get("format")
            fmt = fmt if fmt not in (None, "", "auto") else None
            loop = req.get("loop", pd.get("loop", False))
            if not isinstance(loop, bool):
                raise ValueError("loop must be true or false")
            src = FileSource(path, fmt, loop, rate=rate, duration_s=dur)
            params.update(file=path, format=src.fmt, loop=loop)
            if req.get("preset"):
                params["preset"] = req["preset"]
        else:
            params["level_dbfs"] = level
            if fn == "carrier":
                src = ToneSource(0.0, level, rate=rate, duration_s=dur)
            elif fn == "tone":
                off = _num(req, "offset_hz", 0.0, -9e6, 9e6, "tone offset")
                src = ToneSource(off, level, rate=rate, duration_s=dur)
                params["offset_hz"] = off
            elif fn == "fm":
                dev = _num(req, "deviation_hz", 5000.0, 1, 200000, "deviation")
                af = _num(req, "audio_hz", 1000.0, 1, 20000, "audio frequency")
                wav = self._resolve(req["wav"], "wav") if req.get("wav") else None
                src = FmSource(dev, af, wav, level, rate=rate, duration_s=dur)
                params.update(deviation_hz=dev, audio_hz=None if wav else af, wav=wav)
            else:
                f0 = _num(req, "start_hz", -500000.0, -9e6, 9e6, "sweep start")
                f1 = _num(req, "stop_hz", 500000.0, -9e6, 9e6, "sweep stop")
                per = _num(req, "period_s", 1.0, 0.01, 3600, "sweep period")
                src = SweepSource(f0, f1, per, level, rate=rate, duration_s=dur)
                params.update(start_hz=f0, stop_hz=f1, period_s=per)
        return Plan(fn, src, float(freq), gain, amp, params)

    def _plan_replay(self, req: dict) -> Plan:
        try:
            meta = self.library.get(req.get("capture"))
            path = self.library.path(req.get("capture"))
        except LibraryError as e:
            raise ValueError(str(e)) from None
        base = _num(req, "freq_hz", meta["centre_hz"], 1e6, 6e9, "frequency")
        off = _num(req, "freq_offset_hz", 0.0, -5e6, 5e6, "frequency offset")
        gain = int(_num(req, "tx_gain", 0, 0, 47, "TX gain"))
        amp = req.get("amp", False)
        loop = req.get("loop", False)
        if not isinstance(amp, bool) or not isinstance(loop, bool):
            raise ValueError("amp and loop must be true or false")
        repeats = int(_num(req, "repeats", 1, 1, 100000, "repeats"))
        gap = _num(req, "gap_s", 0.0, 0.0, 3600.0, "gap")
        scale = _num(req, "amplitude", 1.0, 0.01, 4.0, "amplitude")
        dur = _num(req, "duration_s", None, 0.1, 86400 * 7, "duration")
        freq = float(base) + float(off)
        if not 1e6 <= freq <= 6e9:
            raise ValueError("frequency must be between 1 and 6000 MHz")
        src = ReplaySource(path, meta, repeats, loop, gap, scale, dur)
        params = {"tx_gain": gain, "amp": amp, "sample_rate": src.rate, "duration_s": dur, "capture": meta["id"],
                  "capture_name": meta.get("name"), "capture_rate": meta["sample_rate"], "repeats": repeats, "loop": loop,
                  "gap_s": gap, "amplitude": scale, "freq_offset_hz": off}
        plan = Plan("replay", src, freq, gain, amp, params)
        if src.up > 1:
            plan.notes.append(f"Resampled from {meta['sample_rate'] / 1e6:g} to {src.rate / 1e6:g} MS/s (the HackRF needs 2 MS/s or more); "
                              "the centre frequency is unchanged.")
        if meta.get("source_kind") == "rtl":
            plan.notes.append("Captured with an RTL-SDR: its DC spike and mirror image are part of the recording and will be "
                              "transmitted too.")
        plan.notes.append("Replaying someone else's signal is your responsibility. Rolling-code remotes cannot be replayed usefully.")
        return plan

    # ------------------------------------------------------------ capture
    async def start_capture(self, req: dict) -> dict:
        self._loop = asyncio.get_running_loop()
        if self._starting or self._cur is not None or (self._cap is not None and self._cap.running):
            raise _Conflict("busy: stop the current transmission or capture first")
        centre = _num(req, "centre_hz", None, 1e5, 6e9, "centre frequency")
        if centre is None:
            raise ValueError("centre frequency is required")
        rate = int(_num(req, "sample_rate", None, 1e5, 2e7, "sample rate") or 0)
        if not rate:
            raise ValueError("sample rate is required")
        gain = _num(req, "gain", None, 0, 80, "gain")
        dur = _num(req, "duration_s", None, 0.05, 86400, "duration")
        name, note = str(req.get("name") or "")[:80], str(req.get("note") or "")[:1000]
        sm = self.settings.data
        limit = int(min(float(sm["capture_max_mb"]) * 1e6 / 2, float(sm["capture_max_s"]) * rate))
        want = req.get("device")
        slots = [s for s in self.manager.slots if s.present]
        slot = next((s for s in slots if s.id == want), None) if want else (
            next((s for s in slots if s.lease is None), None) or (slots[0] if slots else None))
        if slot is None:
            raise ValueError(f"{want!r} is not a receiver" if want else "no receiver available")
        if slot.lease is not None and slot.lease.app is not self and req.get("take_over") is not True:
            raise _Conflict(f"{slot.name} is in use by {getattr(slot.lease.app, 'title', 'another app')}: stop it first "
                            "or confirm taking the radio over", {"busy": slot.id})
        self._starting = True
        epoch = self._epoch
        loop = asyncio.get_running_loop()
        got = False
        dev = None
        try:
            await self.manager.acquire(self, device=slot.id)
            got = True
            dev = self.manager.new_device(slot)
            await loop.run_in_executor(None, lambda: dev.open(centre, rate, gain, 0))
            if epoch != self._epoch:
                raise DeviceError("stopped while starting")
            cap = Capture(self.library, dev, slot, centre, rate, gain, limit, dur, name, note,
                          on_end=lambda c: self._cap_thread_ended(c))
            self._cap, self._last_cap = cap, None
            cap.start()
        except BaseException:
            if dev is not None:
                try:
                    await loop.run_in_executor(None, dev.close)
                except Exception:
                    pass
            if got:
                await self.manager.release(self)
            raise
        finally:
            self._starting = False
        return self.status()

    async def stop_capture(self) -> dict:
        cap = self._cap
        if cap is not None:
            await asyncio.get_running_loop().run_in_executor(None, cap.stop)
            self._cap_done(cap)
        if cap is not None:
            await self.manager.release(self)
        return self.status()

    def _cap_done(self, cap: Capture) -> None:
        if self._cap is not cap:
            return
        self._cap = None
        self._last_cap = {"id": cap.id if cap.result else None, "reason": cap.reason, "error": cap.error,
                          "capture": cap.result, "n_samples": cap.n}

    def _cap_thread_ended(self, cap: Capture) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def done():
            if self._cap is cap:
                self._cap_done(cap)
                asyncio.ensure_future(self.manager.release(self))
        loop.call_soon_threadsafe(done)

    # ------------------------------------------------------------ start / stop
    def _pick_slot(self, want):
        slots = [s for s in self.manager.slots if s.kind in self.eligible_kinds and s.present]
        if want:
            s = next((x for x in slots if x.id == want), None)
            if s is None:
                raise ValueError(f"{want!r} is not a HackRF receiver")
            return s
        if not slots:
            return None
        return (next((s for s in slots if s.lease and s.lease.app is self), None)
                or next((s for s in slots if s.lease is None), None) or slots[0])

    async def start(self, req: dict) -> dict:
        """Returns the status dict; raises ValueError (bad request), GateError, TxError / DeviceError (radio)."""
        self._loop = asyncio.get_running_loop()
        if self._starting or self._cur is not None:
            raise _Conflict("already transmitting: stop first")
        if self._cap is not None and self._cap.running:
            raise _Conflict("a capture is running: stop it first (the radio is exclusive)")
        plan = self.plan(req)
        try:
            ack = req.get("ack") if isinstance(req.get("ack"), dict) else {}
            auth = self.gate.authorize(plan.lo_hz, plan.hi_hz, ack)
            slot = self._pick_slot(req.get("device"))
            if slot is None:
                raise _Conflict("no HackRF found: plug one in and rescan the receivers" if not self.demo else "no receiver available")
            if slot.lease is not None and slot.lease.app is not self and req.get("take_over") is not True:
                raise _Conflict(f"{slot.name} is in use by {getattr(slot.lease.app, 'title', 'another app')}: stop it first "
                                "or confirm taking the radio over", {"busy": slot.id})
        except BaseException:
            plan.source.close()
            raise
        self._starting = True
        epoch = self._epoch
        loop = asyncio.get_running_loop()
        got_lease = False
        try:
            await self.manager.acquire(self, device=slot.id)
            got_lease = True
            if epoch != self._epoch:
                raise TxError("stopped while starting")
            cur = {"id": None, "function": plan.function, "freq_hz": plan.freq_hz, "params": plan.params, "device": slot.id}
            if slot.kind == "hackrf":
                tx = HackRfTransmitter(slot.serial, slot.index or 0, slot.name, realtime=self.realtime,
                                       on_end=lambda reason, err, c=cur: self._thread_ended(c, reason, err))
            else:
                tx = DemoTransmitter(slot.name, realtime=self.realtime,
                                     on_end=lambda reason, err, c=cur: self._thread_ended(c, reason, err))
            cur["tx"] = tx
            await loop.run_in_executor(None, lambda: tx.start(plan.source, plan.freq_hz, plan.tx_gain, plan.amp, auth))
            if epoch != self._epoch:                     # deactivated / revoked while the tool was starting
                await loop.run_in_executor(None, tx.stop)
                raise TxError("stopped while starting")
            cur["id"] = self.log.start(plan.freq_hz, plan.function, plan.params, slot.id)
            self._cur = cur
            self._last = None
        except BaseException:
            plan.source.close()
            if got_lease:
                await self.manager.release(self)
            raise
        finally:
            self._starting = False
        return self.status()

    async def stop(self) -> dict:
        await self._halt("stopped by user")
        return self.status()

    async def _halt(self, reason: str) -> None:
        """Stop emitting and give the radio back.  Never waits for a lock, so it works whatever else is going on."""
        self._epoch += 1
        cap = self._cap
        if cap is not None:
            await asyncio.get_running_loop().run_in_executor(None, cap.stop)
            self._cap_done(cap)
        cur = self._cur
        if cur is not None:
            await asyncio.get_running_loop().run_in_executor(None, cur["tx"].stop)
            self._finalize(cur, reason, None)
        await self.manager.release(self)

    def _finalize(self, cur: dict, reason: str, err: str | None) -> None:
        if self._cur is not cur:
            return
        self._cur = None
        self.log.stop(cur["id"], reason, err)
        self._last = {"id": cur["id"], "function": cur["function"], "freq_hz": cur["freq_hz"], "reason": reason, "error": err}

    def _thread_ended(self, cur: dict, reason: str, err: str | None) -> None:
        """Writer thread finished by itself (end of data, tool failure)."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def done():
            if reason == "stopped":                      # a stop request is finalised by _halt, which knows why
                return
            if self._cur is cur:
                self._finalize(cur, reason, err)
                asyncio.ensure_future(self.manager.release(self))
        loop.call_soon_threadsafe(done)

    async def shutdown(self) -> None:
        await self._halt("server shutdown")

    # ------------------------------------------------------------ HTTP
    def subapp(self) -> web.Application:
        app = web.Application(client_max_size=1024 ** 2)
        r = app.router
        r.add_get("/", self._index)
        r.add_get("/api/status", self._api_status)
        r.add_get("/api/settings", self._api_settings)
        r.add_post("/api/settings", self._api_settings)
        r.add_post("/api/gate", self._api_gate)
        r.add_post("/api/start", self._api_start)
        r.add_post("/api/stop", self._api_stop)
        r.add_get("/api/log", self._api_log)
        r.add_get("/api/log.csv", self._api_log_csv)
        r.add_post("/api/capture/start", self._api_cap_start)
        r.add_post("/api/capture/stop", self._api_cap_stop)
        r.add_get("/api/library", self._api_lib_list)
        r.add_post("/api/library/import", self._api_lib_import)
        r.add_get("/api/library/{id}", self._api_lib_get)
        r.add_post("/api/library/{id}", self._api_lib_update)
        r.add_delete("/api/library/{id}", self._api_lib_delete)
        r.add_get("/api/library/{id}/preview", self._api_lib_preview)
        r.add_post("/api/library/{id}/trim", self._api_lib_trim)
        r.add_post("/api/library/{id}/autotrim", self._api_lib_autotrim)
        r.add_get("/api/library/{id}/download", self._api_lib_download)
        r.add_get("/api/files", self._api_files)
        r.add_post("/api/files", self._api_upload)
        r.add_delete("/api/files/{name}", self._api_delete)
        if STATIC_DIR.is_dir():
            r.add_static("/static/", STATIC_DIR, follow_symlinks=False)
        return app

    async def _index(self, request):
        f = STATIC_DIR / "index.html"
        if not f.exists():
            return web.Response(status=503, text="UI files are missing (websdr/apps/tx/static/index.html)")
        return web.FileResponse(f, headers={"Cache-Control": "no-cache"})

    async def _api_status(self, request):
        return web.json_response(self.status())

    async def _api_settings(self, request):
        if request.method == "POST":
            try:
                body = await request.json()
                if not isinstance(body, dict):
                    raise ValueError("JSON object expected")
                lic = body.get("licence")
                if lic is not None and not isinstance(lic, bool):
                    raise ValueError("licence must be true or false")
            except ValueError as e:
                return web.json_response({"error": str(e)}, status=400)
            try:
                self.settings.update(lic, body.get("callsign") if isinstance(body.get("callsign"), str) else None,
                                     body.get("capture_max_mb"), body.get("capture_max_s"))
            except ValueError as e:
                return web.json_response({"error": str(e)}, status=400)
        return web.json_response(dict(self.settings.data))

    @staticmethod
    async def _body(request) -> dict:
        try:
            body = await request.json()
        except ValueError:
            raise ValueError("JSON body expected") from None
        if not isinstance(body, dict):
            raise ValueError("JSON object expected")
        return body

    async def _api_gate(self, request):
        try:
            body = await self._body(request)
            plan = self.plan(body)
            plan.source.close()
            d = self.gate.describe(plan.lo_hz, plan.hi_hz, body.get("ack") if isinstance(body.get("ack"), dict) else {})
            d["notes"] = plan.notes
            d["tx_rate"] = plan.source.rate
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response(d)

    async def _api_start(self, request):
        try:
            body = await self._body(request)
            return web.json_response(await self.start(body))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except GateError as e:
            lo_hi = None
            try:
                p = self.plan(await request.json())
                p.source.close()
                lo_hi = self.gate.describe(p.lo_hz, p.hi_hz, {})
            except ValueError:
                pass
            return web.json_response({"error": str(e), "missing": e.missing, "gate": lo_hi}, status=403)
        except _Conflict as e:
            return web.json_response({"error": str(e), **e.extra}, status=409)
        except (TxError, DeviceError) as e:
            return web.json_response({"error": str(e)}, status=503)

    async def _api_stop(self, request):
        return web.json_response(await self.stop())

    async def _api_log(self, request):
        rows = await asyncio.get_running_loop().run_in_executor(None, self.log.rows)
        return web.json_response({"transmissions": rows[::-1]})

    async def _api_log_csv(self, request):
        text = await asyncio.get_running_loop().run_in_executor(None, self.log.csv)
        return web.Response(text=text, content_type="text/csv", headers={"Content-Disposition": 'attachment; filename="transmissions.csv"'})

    async def _api_files(self, request):
        files = []
        if self.iq_dir.is_dir():
            for p in sorted(self.iq_dir.iterdir()):
                if p.is_file():
                    files.append({"name": p.name, "bytes": p.stat().st_size})
        return web.json_response({"files": files, "dir": str(self.iq_dir)})

    async def _api_upload(self, request):
        try:
            reader = await request.multipart()
            part = await reader.next()
            if part is None or part.name != "file" or not part.filename:
                raise ValueError("multipart field 'file' with a file is required")
            name = _safe_name(unquote(part.filename))
            ext = Path(name).suffix.lower()
            if ext not in EXTENSIONS and ext != ".wav":
                raise ValueError("file type must be .cs8, .bin, .cu8, .cs16, .cf32 or .wav")
            self.iq_dir.mkdir(parents=True, exist_ok=True)
            dest = self.iq_dir / name
            tmp = dest.with_name(dest.name + ".part")
            size = 0
            with open(tmp, "wb") as f:
                while True:
                    chunk = await part.read_chunk(1 << 20)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise ValueError("file is larger than 4 GiB")
                    f.write(chunk)
            os.replace(tmp, dest)
        except ValueError as e:
            try:
                tmp.unlink()
            except (OSError, UnboundLocalError):
                pass
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response({"name": name, "bytes": size})

    async def _api_delete(self, request):
        p = self.iq_dir / _safe_name(request.match_info["name"])
        if not p.is_file():
            return web.json_response({"error": "no such file"}, status=404)
        cur = self._cur
        if cur and str(p) in (cur["params"].get("file"), cur["params"].get("wav")):
            return web.json_response({"error": "the file is being transmitted"}, status=409)
        p.unlink()
        return web.json_response({"deleted": p.name})


    # ------------------------------------------------------------ capture / library HTTP
    @staticmethod
    def _lib_error(e: Exception):
        status = 404 if "no such capture" in str(e) else 400
        return web.json_response({"error": str(e)}, status=status)

    async def _api_cap_start(self, request):
        try:
            return web.json_response(await self.start_capture(await self._body(request)))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except _Conflict as e:
            return web.json_response({"error": str(e), **e.extra}, status=409)
        except (DeviceError, RuntimeError) as e:
            return web.json_response({"error": str(e)}, status=503)

    async def _api_cap_stop(self, request):
        return web.json_response(await self.stop_capture())

    async def _blocking(self, fn, *a, **k):
        return await asyncio.get_running_loop().run_in_executor(None, lambda: fn(*a, **k))

    async def _api_lib_list(self, request):
        return web.json_response({"captures": await self._blocking(self.library.list), "dir": str(self.library.dir)})

    async def _api_lib_get(self, request):
        try:
            return web.json_response(self.library.get(request.match_info["id"]))
        except LibraryError as e:
            return self._lib_error(e)

    async def _api_lib_update(self, request):
        try:
            body = await self._body(request)
            return web.json_response(await self._blocking(
                self.library.update, request.match_info["id"], **{k: body[k] for k in ("name", "note", "centre_hz", "sample_rate") if k in body}))
        except (LibraryError, ValueError) as e:
            return self._lib_error(e)

    async def _api_lib_delete(self, request):
        cur = self._cur
        cid = request.match_info["id"]
        if cur and cur["params"].get("capture") == cid:
            return web.json_response({"error": "the capture is being transmitted"}, status=409)
        try:
            self.library.delete(cid)
        except LibraryError as e:
            return self._lib_error(e)
        return web.json_response({"deleted": cid})

    async def _api_lib_preview(self, request):
        try:
            return web.json_response(await self._blocking(self.library.preview, request.match_info["id"]))
        except LibraryError as e:
            return self._lib_error(e)

    async def _api_lib_trim(self, request):
        try:
            b = await self._body(request)
            s0, s1 = _num(b, "start_s", None, 0, 1e7, "start"), _num(b, "end_s", None, 0, 1e7, "end")
            if s0 is None or s1 is None or s1 <= s0:
                raise ValueError("give start_s and end_s (end after start)")
            return web.json_response(await self._blocking(self.library.trim, request.match_info["id"], s0, s1, text_or_none(b.get("name"))))
        except (LibraryError, ValueError) as e:
            return self._lib_error(e)

    async def _api_lib_autotrim(self, request):
        try:
            b = await self._body(request) if request.can_read_body else {}
            thr = _num(b, "threshold_db", 10.0, 1.0, 60.0, "threshold")
            mar = _num(b, "margin_ms", 2.0, 0.0, 1000.0, "margin")
            return web.json_response(await self._blocking(self.library.auto_trim, request.match_info["id"], thr, mar,
                                                          b.get("save") is True, text_or_none(b.get("name"))))
        except (LibraryError, ValueError) as e:
            return self._lib_error(e)

    async def _api_lib_download(self, request):
        cid = request.match_info["id"]
        try:
            meta = self.library.get(cid)
            if request.query.get("what") == "meta":
                return web.json_response(meta, headers={"Content-Disposition": f'attachment; filename="{cid}.json"'})
            return web.FileResponse(self.library.path(cid), headers={"Content-Disposition": f'attachment; filename="{cid}.cs8"'})
        except LibraryError as e:
            return self._lib_error(e)

    async def _api_lib_import(self, request):
        """multipart: ``file`` (cu8 / cs8 / bin / cs16 / cf32, or an FM-tab .zip), optional ``sidecar`` (.json) and text fields
        ``freq_hz``, ``sample_rate``, ``format``, ``name``, ``note`` (entered by hand when there is no sidecar)."""
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.tmp_dir / f"import-{os.getpid()}-{int(time.time() * 1000)}"
        tmp.mkdir()
        try:
            fields, fname, side = {}, "", None
            reader = await request.multipart()
            async for part in reader:
                if part.name == "file" and part.filename:
                    fname = _safe_name(unquote(part.filename))
                    size = 0
                    with open(tmp / "upload", "wb") as f:
                        while True:
                            c = await part.read_chunk(1 << 20)
                            if not c:
                                break
                            size += len(c)
                            if size > MAX_UPLOAD:
                                raise ValueError("file is larger than 4 GiB")
                            f.write(c)
                elif part.name == "sidecar":
                    raw = await part.read(decode=False)
                    if len(raw) > 1 << 20:
                        raise ValueError("sidecar is too large")
                    try:
                        side = json.loads(raw.decode("utf-8"))
                    except ValueError:
                        raise ValueError("sidecar is not valid JSON") from None
                elif part.name:
                    fields[part.name] = (await part.text())[:200]
            if not (tmp / "upload").exists():
                raise ValueError("multipart field 'file' with a file is required")
            return web.json_response(await self._blocking(self._import, tmp, fname, fields, side))
        except (ValueError, LibraryError, OSError) as e:
            return self._lib_error(e) if not isinstance(e, OSError) else web.json_response({"error": str(e)}, status=400)
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    def _import(self, tmp: Path, fname: str, fields: dict, side) -> dict:
        src = tmp / "upload"
        ext = Path(fname).suffix.lower()
        if ext == ".zip":
            src, fmt, zside = unzip_iq(src, tmp)
            side = side or zside
        elif ext in IQ_EXT:
            fmt = IQ_EXT[ext]
        else:
            fmt = None
        sc = read_sidecar(side or {})
        fmt = fields.get("format") or fmt or sc.get("format")
        fmt = {"cu8": "cu8", "cs8": "cs8", "cs16": "cs16", "cf32": "cf32", "bin": "cs8"}.get(str(fmt))
        if fmt is None:
            raise LibraryError("unknown file type: choose the format (cs8, cu8, cs16 or cf32)")

        def number(key, alt):
            v = fields.get(key)
            if v not in (None, ""):
                try:
                    return float(v)
                except ValueError:
                    raise LibraryError(f"{key} must be a number") from None
            return alt
        centre = number("freq_hz", sc.get("centre_hz"))
        rate = number("sample_rate", sc.get("sample_rate"))
        return self.library.import_file(src, fmt, centre, rate, fields.get("name") or sc.get("name") or Path(fname).stem,
                                        fields.get("note", ""), sc.get("gain"), source="imported " + fname, source_kind="file",
                                        start_time=sc.get("start_time") if isinstance(sc.get("start_time"), (int, float)) else None)

    def add_capture_bytes(self, data: bytes, fmt: str, centre_hz: float, sample_rate: float, name: str = "", note: str = "",
                          source: str = "") -> dict:
        """Programmatic import (used by the 433 MHz sensors app for 'Send to Transmit library')."""
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.tmp_dir / f"bytes-{os.getpid()}-{int(time.time() * 1000)}"
        tmp.write_bytes(data)
        try:
            return self.library.import_file(tmp, fmt, centre_hz, sample_rate, name, note, None, source=source, source_kind="rtl")
        finally:
            tmp.unlink(missing_ok=True)


def text_or_none(v):
    return str(v)[:80] if isinstance(v, str) and v.strip() else None


class _Conflict(Exception):
    def __init__(self, message: str, extra: dict | None = None) -> None:
        super().__init__(message)
        self.extra = extra or {}


def _safe_name(name: str) -> str:
    base = os.path.basename(str(name).replace("\\", "/"))
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).lstrip(".")
    if not base:
        raise ValueError("invalid file name")
    return base[:120]
