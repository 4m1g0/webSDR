"""What the MCP tools do.  Everything runs in the server's event loop, on the applications that the browser shows: the user sees
in the tabs what the assistant tunes and receives."""
from __future__ import annotations

import asyncio
import base64
import collections
import logging
import math
import struct
import time

import numpy as np

from ..apps.lora import gateway
from ..device import DeviceError
from . import png
from .protocol import ToolError, text
from .session import Hold, spectrum_db

log = logging.getLogger("websdr.mcp")

POLL = 0.1
READY = 5.0
_W = struct.Struct("<BIddI")
_KEEP = {"aprs": ("packet",), "ais": ("message", "alert"), "adsb": ("message", "alert"), "dmr": ("call", "event", "message"), "sonde": ("frame",)}
_FREQ = ("aprs", "dmr", "sonde")                # the others live on one fixed frequency
_NOISE = {"plans", "mhdr", "mtype_id", "major", "devaddr_int", "fctrl_byte", "fcnt_track", "has_fport", "devaddr_info"}


# ---------------------------------------------------------------- comparing
def _hex(s: str, name: str) -> str:
    h = "".join(s.lower().replace("0x", "").split()).replace(":", "").replace("-", "")
    try:
        bytes.fromhex(h)
    except ValueError:
        raise ToolError(f"{name} is not hexadecimal: {s!r}") from None
    return h


def _get(item, path: str):
    for k in path.split("."):
        if isinstance(item, dict) and k in item:
            item = item[k]
        elif isinstance(item, list) and k.isdigit() and int(k) < len(item):
            item = item[int(k)]
        else:
            return None
    return item


def _equal(got, want) -> bool:
    if isinstance(want, dict) and want and set(want) <= {"min", "max"}:
        return isinstance(got, (int, float)) and not isinstance(got, bool) and want.get("min", got) <= got <= want.get("max", got)
    if isinstance(want, bool) or isinstance(got, bool):
        return isinstance(want, bool) and isinstance(got, bool) and got == want
    if isinstance(want, (int, float)) and isinstance(got, (int, float)):
        return math.isclose(got, want, rel_tol=1e-6, abs_tol=1e-6)
    if isinstance(want, str) and isinstance(got, (str, int, float)):
        return str(got).lower() == want.lower()
    return got == want


def mismatch(item: dict, fields: dict) -> str | None:
    for path, want in fields.items():
        got = _get(item, path)
        if not _equal(got, want):
            return f"{path} is {got!r}, expected {want!r}"
    return None


def _lora_wants(m: dict) -> dict:
    out = dict(m)
    for k in ("payload_hex", "payload_contains_hex"):
        if k in out:
            out[k] = _hex(out[k], k)
    return out


def _lora_differs(f: dict, m: dict) -> str | None:
    got = f["payload_hex"] or ""
    if "payload_hex" in m and got != m["payload_hex"]:
        return f"payload_hex is {got or 'empty'}"
    if "payload_contains_hex" in m:
        want = m["payload_contains_hex"]
        if not any(got.startswith(want, i) for i in range(0, len(got), 2)):
            return "the payload does not contain those bytes"
    if "text_contains" in m and m["text_contains"].encode() not in bytes.fromhex(got):
        return "the payload does not contain that text"
    if "crc_ok" in m and f["crc_ok"] is not m["crc_ok"]:
        return f"crc_ok is {f['crc_ok']}"
    return mismatch(f, m.get("fields", {}))


def _sensor_differs(r: dict, m: dict) -> str | None:
    if "model" in m and m["model"].lower() not in str(r.get("model") or "").lower():
        return f"model is {r.get('model')!r}"
    for k in ("id", "channel"):
        if k in m and not _equal(r.get(k), m[k]) and str(r.get(k)) != str(m[k]):
            return f"{k} is {r.get(k)!r}"
    if "bits_hex" in m and not any(row["hex"].lower() == m["bits_hex"].lower() for row in (r.get("guess") or {}).get("rows", [])):
        return "no row has those bits"
    return mismatch(r, m.get("fields", {}))


# ---------------------------------------------------------------- what is returned
def _round(v, n: int = 2):
    return round(v, n) if isinstance(v, float) and math.isfinite(v) else None if isinstance(v, float) else v


def lora_frame(p: dict) -> dict:
    d, a = p.get("decoded") or {}, p.get("debug") or {}
    raw = d.get("payload_hex") or ""
    out = {"id": p["id"], "t": _round(p.get("t"), 3), "freq_hz": round(p.get("freq_hz") or 0), "sf": p.get("sf"), "bw_hz": p.get("bw"),
           "cr": d.get("cr"), "sync_word": p.get("sync_word"), "snr_db": _round(p.get("snr_db"), 1), "rssi_dbfs": _round(p.get("rssi_dbfs"), 1),
           "cfo_hz": _round(p.get("cfo_hz"), 0), "airtime_ms": _round(p.get("airtime_ms")), "preamble_syms": p.get("preamble_syms"),
           "iq_inverted": bool(p.get("iq_inverted")), "header_ok": bool(d.get("header_ok")), "crc_ok": d.get("crc_ok"), "length": d.get("length"), "payload_hex": raw}
    try:
        s = bytes.fromhex(raw).decode()
        if s and s.isprintable():
            out["payload_text"] = s
    except ValueError:
        pass
    if a.get("network") in ("lorawan", "meshtastic"):
        out["network"], out["summary"] = a["network"], a.get("summary")
        out[a["network"]] = {k: v for k, v in a[a["network"]].items() if k not in _NOISE}
    return out


def _guess(g: dict | None, rows: int = 12) -> dict | None:
    if not g:
        return None
    return {**{k: g.get(k) for k in ("modulation", "short", "long", "bit_us", "reset")}, "confidence": _round(g.get("confidence")),
            "rows": g.get("rows", [])[:rows], "n_rows": len(g.get("rows", []))}


def sensor_items(app, since: int) -> list[dict]:
    """One item per reading of each transmission; a repeated reading counts again (the tab only updates a counter)."""
    out = []
    with app._dsp_lock:
        by_seq = {e["seq"]: e for e in app.events}
        first = collections.defaultdict(list)
        for e in app.events:
            first[e["burst_id"]].append(e)
        for bid, rec in app.bursts.items():
            if bid <= since:
                continue
            b = rec["burst"]
            train = b.train
            head = {"burst_id": bid, "t": _round(b.t, 3), "freq_hz": round(b.freq_hz), "modulation": b.mode, "snr_db": _round(float(b.snr_db), 1),
                    "rssi_dbfs": _round(float(b.rssi_db), 1), "n_pulses": len(train) if train else 0,
                    "duration_ms": _round((train.duration_us if train else 0) / 1000.0)}
            evs = list(first.get(bid, []))
            again = by_seq.get((rec["event"] or {}).get("repeat_of"))
            if again is not None:
                evs.append(again)
            for e in evs:
                out.append({**head, "decoded": True, "model": e["model"], "id": e["id"], "channel": e["channel"],
                            "fields": {k: _round(v, 4) for k, v in e["fields"].items()}, "integrity": e["mic"]})
            if not evs:
                out.append({**head, "decoded": False, "guess": _guess(rec["guess"])})
    return out


def find_signals(lines: np.ndarray, start: float, step: float, threshold: float) -> tuple[list[dict], float]:
    """Signals in a (time, frequency) array of dB, and the average noise level."""
    top, avg = lines.max(axis=0), 10 * np.log10(np.mean(10 ** (lines / 10), axis=0))
    n = len(top)
    k = max(1, min(24, n // 32))
    mids = [np.median(c) for c in np.array_split(top, k)]
    edges = (np.arange(k) + 0.5) * n / k
    floor = np.minimum(np.interp(np.arange(n), edges, mids), np.median(top))        # the edges of a capture are lower, a wide signal is not noise
    noise = float(np.median(avg))
    on = np.flatnonzero(top > floor + threshold)
    out = []
    for g in np.split(on, np.flatnonzero(np.diff(on) > 3) + 1) if len(on) else []:
        a, b = int(g[0]), int(g[-1]) + 1
        i = a + int(np.argmax(top[a:b]))
        active = (lines[:, a:b] > floor[a:b] + threshold).any(axis=1)
        out.append({"freq_hz": round(start + i * step), "centre_hz": round(start + (a + b - 1) / 2 * step), "width_hz": round((b - a) * step),
                    "peak_db": _round(float(top[i]), 1), "above_noise_db": _round(float(top[i]) - noise, 1), "on_share": _round(float(active.mean()))})
    return sorted(out, key=lambda s: -s["peak_db"]), noise


# ---------------------------------------------------------------- the tools
class Toolbox:
    def __init__(self, manager, apps: dict, instances: dict) -> None:
        self.manager, self.apps, self.instances = manager, apps, instances
        self.holds: dict[str, Hold] = {}
        self.calls: collections.deque = collections.deque(maxlen=20)
        self._lock: asyncio.Lock | None = None                # one tool at a time changes what is being received

    async def call(self, name: str, args: dict, progress=None, base: str = "") -> list[dict]:
        self._lock = self._lock or asyncio.Lock()
        rec = {"t": time.time(), "tool": name, "ok": None}
        self.calls.append(rec)
        try:
            out = await getattr(self, "t_" + name)(args, progress or (lambda *_: None), base)
            rec["ok"] = True
            return out if isinstance(out, list) else [text(out)]
        except (ToolError, DeviceError, ValueError, OSError) as e:
            rec["ok"], rec["error"] = False, str(e)
            raise ToolError(str(e) or type(e).__name__) from e
        except Exception as e:
            log.exception("tool %s failed", name)
            rec["ok"], rec["error"] = False, repr(e)
            raise ToolError(f"internal error in {name}: {e!r}") from e
        finally:
            if rec["ok"] is None:                              # cancelled
                rec["ok"], rec["error"] = False, "cancelled"

    def activity(self) -> dict:
        """For the panel of the page; no arguments, they may carry keys."""
        return {"listening": [{"app": h.app.id, "title": h.app.title, "minutes_left": round(h.left_s / 60, 1)} for h in self.holds.values()],
                "calls": list(self.calls)[::-1]}

    async def drop(self, app_id: str) -> None:
        h = self.holds.get(app_id)
        if h is not None:
            await h.end("stopped from the WebSDR page")

    async def close(self, why: str = "MCP was switched off") -> None:
        for h in list(self.holds.values()):
            await h.end(why)

    # ---- finding and starting applications
    def _app(self, base: str, a: dict):
        n = int(a.get("instance") or 1)
        id = base if n == 1 else f"{base}-{n}"
        app = self.apps.get(id)
        if app is None:
            raise ToolError(f"{id} is not available in this WebSDR")
        return app

    def _hold(self, base: str, a: dict, starter: str) -> Hold:
        app = self._app(base, a)
        h = self.holds.get(app.id)
        if h is None:
            raise ToolError(f"nothing is listening on {app.id}: call {starter} first (it may have ended because no call used it for a while)")
        h.touch()
        return h

    def _forget(self, h: Hold) -> None:
        if self.holds.get(h.app.id) is h:
            del self.holds[h.app.id]

    def _displaced(self, app, freq: float, take_over: bool) -> None:
        """Refuse to stop somebody else's reception unless told to."""
        lost = [x for x in self.manager.displaced(app, freq) if not self.manager._winding_down(x)]
        if lost and not take_over:
            names = ", ".join(x.title for x in lost)
            mine = [x.id for x in lost if x.id in self.holds]
            raise ToolError(f"no free receiver: this would stop {names}. " + (
                f"It was started here: call stop with app={mine[0]!r} first if it is no longer needed."
                if mine else "Ask the user before calling again with take_over=true."))

    async def _start(self, app, a: dict, freq: float, configure, saved: tuple[str, ...], ready) -> Hold:
        """Apply the settings (``configure``) and leave ``app`` running with a hold on it.  Nothing changes if it cannot be done."""
        running = bool(app.status().get("running"))
        want = a.get("receiver")
        if want:
            s = self.manager.slot(want)
            if s is None or not s.present:
                raise ToolError(f"unknown receiver {want!r}; there are: {', '.join(s.id for s in self.manager.slots if s.present) or 'none'}")
        move = running and want and all(s.id != want for s in self.manager.holds(app))
        before = {n: dict(v) if (v := getattr(app, n)) is not None else None for n in saved}
        pref = app.device_pref

        def restore(names) -> None:
            for n in names:
                setattr(app, n, before[n])
            if hasattr(app, "_rebuild"):
                with app._dsp_lock:
                    app._rebuild()
        if running and not move:
            try:
                await configure(True)
            except Exception:
                restore([n for n in saved if n != "hw"])       # hw always says how the receiver is really tuned
                raise
        else:
            if move:
                app.device_pref = want
                try:
                    self._displaced(app, freq, bool(a.get("take_over")))
                    await app.deactivate()
                finally:
                    app.device_pref = pref
            try:
                await configure(False)
                if want:
                    app.device_pref = want
                self._displaced(app, freq, bool(a.get("take_over")))
                await app.activate()
            except Exception:
                restore(saved)
                raise
            finally:
                app.device_pref = pref
        h = self.holds.get(app.id)
        if h is None:
            h = self.holds[app.id] = Hold(app, not running, self._forget)
            for i in self.instances.get(app.base_id or "", []):
                if i.app is app and not i.created:             # so that the user sees its tab
                    i.created = True
                    self.manager._notify()
        h.minutes = float(a.get("hold_minutes") or 15.0)
        h.touch()
        end = time.monotonic() + READY
        while not ready():
            if not app.status().get("running"):
                raise ToolError(f"reception stopped: {app.status().get('error') or 'unknown reason'}")
            if time.monotonic() > end:
                raise ToolError("the receiver gives no samples")
            await asyncio.sleep(0.05)
        h.peak = None
        return h

    def _where(self, app) -> dict:
        s = next(iter(self.manager.holds(app)), None)
        return {"id": s.id if s else None, "name": s.title if s else None, "synthetic_signals": s is not None and s.kind == "synthetic",
                "shared_with": [le.app.title for le in s.leases if le.app is not app] if s else []}

    # ---- waiting
    async def _collect(self, h: Hold, a: dict, fetch, newest, differs, progress) -> dict:
        """The common part of every "wait for" tool.  ``fetch(since)``: items after the cursor; ``newest()``: the cursor now."""
        since = int(a.get("since", h.cursor))
        if since > newest():
            raise ToolError(f"cursor {since} is ahead of {newest()}: it is from before a restart of WebSDR. Listen again.")
        count, wait = int(a.get("count") or 1), float(a.get("timeout_s", 30.0))
        t0, seen, good, bad = time.monotonic(), None, [], []
        h.busy += 1
        try:
            while True:
                now = newest()
                if now != seen:
                    seen, good, bad = now, [], []
                    for it in fetch(since):
                        why = differs(it)
                        good.append(it) if why is None else bad.append((it, why))
                spent = time.monotonic() - t0
                stopped = h.ended or (None if h.app.status().get("running") else h.app.status().get("error") or "it was closed")
                if len(good) >= count or spent >= wait or stopped:
                    break
                progress(round(spent, 1), wait, f"{len(good)} of {count} received")
                await asyncio.sleep(min(POLL, max(0.01, wait - spent)))
        finally:
            h.busy -= 1
            h.touch()
        limit = int(a.get("limit") or 20)
        out = {"ok": len(good) >= count, "received": len(good), "expected": count, "waited_s": round(spent, 1), "cursor": seen, "items": good[-limit:]}
        if len(good) > limit:
            out["not_shown"] = len(good) - limit
        if bad:
            out["others"] = [{**it, "why_not": why} for it, why in bad[-5:]]
            out["others_total"] = len(bad)
        if stopped:
            out["reception_stopped"] = stopped
        if not out["ok"]:
            out["energy_seen"] = h.energy()
        return out

    # ---- general
    async def t_status(self, a, progress, base):
        rx = []
        for s in self.manager.slots:
            if s.present:
                i = s.info()
                rx.append({"id": s.id, "name": s.title, "kind": s.kind, "center_hz": i.get("center_hz"), "sample_rate": i.get("sample_rate"),
                           "used_by": [le.app.title for le in s.leases], "reserved": s.reserved, "antenna": s.antenna or None, "bias_tee": s.bias,
                           "protected": any(getattr(le.app, "protected", False) for le in s.leases)})
        return {"receivers": rx, "synthetic_signals": bool(rx) and all(r["kind"] == "synthetic" for r in rx),
                "listening": [{"app": h.app.id, "settings": self._settings(h.app), "start_cursor": h.cursor, "minutes_left": round(h.left_s / 60, 1)}
                              for h in self.holds.values()],
                "running": [x.id for x in self.apps.values() if x.status().get("running")], "page": base + "/"}

    @staticmethod
    def _settings(app) -> dict:
        out = {}
        if getattr(app, "multi", None):
            out["channel_plan"], out["channels_hz"] = app.multi["plan"], app.multi["channels"]
        for n in ("ch", "set", "phy"):
            v = getattr(app, n, None)
            if isinstance(v, dict):
                out.update(v)
        hw = getattr(app, "hw", None) or {}
        return {**out, "center_hz": hw.get("center_hz"), "gain_db": hw.get("gain"), "ppm": hw.get("ppm")}

    async def t_stop(self, a, progress, base):
        want = a.get("app")
        if want and want not in self.holds:
            raise ToolError(f"{want!r} was not started here; listening now: {', '.join(self.holds) or 'nothing'}")
        async with self._lock:
            gone = [h for id, h in self.holds.items() if not want or id == want]
            for h in gone:
                await h.end("stopped")
        return {"stopped": [h.app.id for h in gone], "still_running_for_the_user": [h.app.id for h in gone if h.app.status().get("running")]}

    # ---- LoRa
    async def t_lora_listen(self, a, progress, base):
        app = self._app("lora", a)
        plan, bw = a.get("channel_plan"), int(a.get("bw_hz") or 125000)
        if ("freq_hz" in a) == bool(plan):
            raise ToolError("give either freq_hz (one channel) or channel_plan (all its channels at once)")
        if plan and (bw != 125000 or a.get("sf") in (5, 6)):
            raise ToolError("a channel plan is received with 125 kHz and SF7 to SF12")
        chans = next(g["channels"] for g in gateway.groups() if g["id"] == plan) if plan else None
        f = float(chans[0] if plan else a["freq_hz"])
        imp = a.get("implicit_header")

        async def configure(running: bool) -> None:
            hw = dict(app.hw)
            need = 1920000 if bw == 500000 else 1024000
            rate = int(a.get("sample_rate") or max(hw["sample_rate"], need))
            reach = 0.45 * rate - bw / 2
            new = {}
            if rate != hw["sample_rate"]:
                new["sample_rate"] = rate
            if not running or abs(f - hw["center_hz"]) > reach:
                new["center_hz"] = f + min(0.25 * rate, reach)          # keeps the channel off the DC spike of the receiver
            if "gain_db" in a:
                new["gain"] = a["gain_db"]
            if "ppm" in a:
                new["ppm"] = a["ppm"]
            app.multi = None
            app.ch = {"freq_hz": f, "bw": bw, "sf": int(a["sf"]) if a.get("sf") else "auto", "sync_word": a.get("sync_word")}
            app.phy = {"iq_inverted": bool(a.get("iq_inverted")), "ldro": a.get("ldro"),
                       "implicit": {"length": int(imp["length"]), "cr": int(imp["cr"]), "crc": bool(imp.get("crc", True))} if imp else None}
            if plan:
                new.pop("center_hz", None)
                new.pop("sample_rate", None)
                if new:
                    await app._hardware(new)
                await app._set_multi({"plan": plan, "direction": "down" if a.get("iq_inverted") else "up"})
            elif new:
                await app._hardware(new)
            else:
                app._rebuild()
                app._broadcast_state()
        async with self._lock:
            h = await self._start(app, a, f, configure, ("hw", "ch", "phy", "multi"), lambda: bool(app._stats))
        h.cursor = app._next_id - 1
        return {"listening": True, "app": app.id, "cursor": h.cursor, "settings": self._settings(app), "receiver": self._where(app),
                "noise_dbfs": _round(app._stats.get("noise_db"), 1), "viewers": len(app.clients) - 1}

    async def t_lora_frames(self, a, progress, base):
        h = self._hold("lora", a, "lora_listen")
        app, m = h.app, _lora_wants(a.get("match") or {})
        done: dict[int, dict] = {}

        def fetch(since):
            return [done.get(p["id"]) or done.setdefault(p["id"], lora_frame(p)) for p in list(app.packets) if p["id"] > since]

        def newest():
            return max(h.cursor, app.packets[-1]["id"] if app.packets else 0)
        out = await self._collect(h, a, fetch, newest, lambda f: _lora_differs(f, m), progress)
        if not out["ok"] and not out.get("reception_stopped"):
            st = app._stats or {}
            out["channel"] = {"activity": _round(st.get("activity")), "likely_sf": st.get("best_sf") if (st.get("sf_confidence") or 0) > 0.15 else None,
                              "noise_dbfs": _round(st.get("noise_db"), 1)}
            out["energy_in_channel"] = h.energy(app.ch["freq_hz"] - app.ch["bw"] / 2, app.ch["freq_hz"] + app.ch["bw"] / 2)
            out["hint"] = self._plan_hint(app, out) if app.multi else self._lora_hint(app, out)
        return out

    @staticmethod
    def _plan_hint(app, out) -> str:
        if out.get("others") or out["received"]:
            return "frames arrived, but not enough like the ones expected: see others and why_not"
        what = "downlink (inverted IQ)" if app.multi["direction"] == "down" else "uplink"
        return (f"no {what} preamble of SF7 to SF12 in any of the {len(app.multi['channels'])} channels"
                + (f", though there was a signal at {out['energy_seen']['freq_hz'] / 1e6:.3f} MHz: check bandwidth, frequency and modulation" if out["energy_seen"] else
                   ": check that the device transmits, that its frequency is in the plan, and the antenna"))

    @staticmethod
    def _lora_hint(app, out) -> str:
        if out.get("others") or out["received"]:
            return "frames arrived, but not enough like the ones expected: see others and why_not"
        e, ch = out["energy_seen"], app.ch
        if e is None:
            return "nothing was transmitted in the captured band: check that the device transmits, its frequency and the antenna; spectrum can look wider"
        if out["energy_in_channel"] is None:
            return f"nothing in the channel, but there was a signal {(e['freq_hz'] - ch['freq_hz']) / 1000:+.0f} kHz away: if it is the device, its frequency is wrong"
        fixed = f"SF{ch['sf']}" if ch["sf"] != "auto" else "SF7 to SF12 (SF5 and SF6 have to be asked for)"
        return (f"there was a signal in the channel that is not a frame with {fixed}, {ch['bw'] / 1000:g} kHz, "
                f"{'inverted' if app.phy['iq_inverted'] else 'normal'} IQ" + (f" and sync word {ch['sync_word']}" if ch["sync_word"] is not None else "")
                + ": check bandwidth, SF, IQ inversion and modulation. If the device is very close, lower gain_db")

    async def t_lora_inspect(self, a, progress, base):
        h = self._hold("lora", a, "lora_listen")
        app, pid = h.app, int(a["id"])
        p = app._packet(pid)
        if p is None:
            raise ToolError(f"frame {pid} is not kept any more, or never existed")
        loop = asyncio.get_running_loop()
        d = await loop.run_in_executor(None, app._export_packet, p)
        g = dict(d.get("debug") or {})
        marks = (g.get("phy") or {}).pop("symbol_margins", None)
        out = {"frame": lora_frame(p), "phy": g.get("phy"), "note": g.get("note"), "stages": g.get("stages"), "symbols": p.get("symbols"), "symbol_margins_0_255": marks}
        if a.get("auto_try"):
            out["auto_try"] = (await loop.run_in_executor(None, app._auto_try, {"id": pid, "iq": app._packet_iq(pid) is not None}))["results"][:12]
        root = f"{base}/{app.id}/api/packets/{pid}"
        out["links"] = {"json": f"{root}/export.json"}
        pic = None
        if app._packet_iq(pid) is not None:
            out["links"]["iq_cu8"] = f"{root}/iq.cu8"
            if a.get("image", True):
                c = await loop.run_in_executor(None, app._chirps_build, pid)
                v = np.frombuffer(base64.b64decode(c["u8_b64"]), np.uint8).reshape(c["rows"], c["cols"])
                pic = png.block(png.heat(v[::-1]))
                out["picture"] = f"chirps: {c['n_samples'] / c['fs'] * 1000:.1f} ms from left to right, {c['bw'] / 1000:g} kHz from bottom to top"
        return [text(out)] + ([pic] if pic else [])

    async def t_lora_keys(self, a, progress, base):
        h = self._hold("lora", a, "lora_listen")
        await h.app._command(h.client, {"type": "debug_keys", "lorawan": a.get("sessions"), "app_keys": a.get("app_keys"), "mesh": a.get("mesh_channels")})
        return {"sessions": len(a.get("sessions") or []), "app_keys": len(a.get("app_keys") or []), "mesh_channels": [c.name for c in h.app.mesh_channels],
                "frames_analysed_again": len(h.app.packets)}

    async def t_lora_record(self, a, progress, base):
        h = self._hold("lora", a, "lora_listen")
        app, sec = h.app, float(a["seconds"])
        nxt = app._next_cap
        await app._command(h.client, {"type": "record", "seconds": sec})
        t0 = time.monotonic()
        h.busy += 1
        try:
            while nxt not in app.captures:
                if h.ended or not app.status().get("running") or time.monotonic() - t0 > sec + 15:
                    raise ToolError("the recording was not finished: reception stopped")
                progress(round(time.monotonic() - t0, 1), sec, "recording")
                await asyncio.sleep(POLL)
        finally:
            h.busy -= 1
            h.touch()
        c = app.captures[nxt]
        return {"link": f"{base}/{app.id}/api/capture/{nxt}.cu8", "center_hz": c["freq_hz"], "sample_rate": c["sample_rate"], "bytes": len(c["data"]),
                "format": "unsigned 8-bit I,Q", "note": "only the last 3 recordings are kept, in memory"}

    # ---- sensors
    async def t_sensors_listen(self, a, progress, base):
        app = self._app("ism", a)
        f = float(a.get("freq_hz") or 433.92e6)

        async def configure(running: bool) -> None:
            app.set = {"squelch_db": float(a.get("squelch_db") or 9.0), "mode": a.get("modulation") or "auto",
                       "burst_gap_ms": float(a.get("burst_gap_ms") or 20.0), "min_pulses": int(a.get("min_pulses") or 6)}
            new = {}
            rate = int(a.get("sample_rate") or (app.hw["sample_rate"] if running else 250000))
            if rate != app.hw["sample_rate"]:
                new["sample_rate"] = rate
            if "gain_db" in a:
                new["gain"] = a["gain_db"]
            if "ppm" in a:
                new["ppm"] = a["ppm"]
            if new:
                await app._hardware(new)
            if running and f == app.ch["freq_hz"]:
                app._rebuild()
                app._broadcast_state()
            elif running:
                await app._channel({"freq_hz": f})
            else:
                await app._hardware({"center_hz": f})
        async with self._lock:
            h = await self._start(app, a, f, configure, ("hw", "ch", "set"), lambda: app._det is not None and app._det.noise is not None)
        h.cursor = app._burst_id - 1
        return {"listening": True, "app": app.id, "cursor": h.cursor, "settings": self._settings(app), "receiver": self._where(app),
                "noise_dbfs": _round(float(app._det.noise_db), 1), "viewers": len(app.clients) - 1}

    async def t_sensors_frames(self, a, progress, base):
        h = self._hold("ism", a, "sensors_listen")
        app, m = h.app, dict(a.get("match") or {})
        if "bits_hex" in m:
            m["bits_hex"] = "".join(m["bits_hex"].lower().replace("0x", "").split())
        unknown = bool(a.get("include_unknown") or "bits_hex" in m)

        def differs(r):
            if not r["decoded"] and not unknown:
                return "no protocol decodes it"
            return _sensor_differs(r, m)
        out = await self._collect(h, a, lambda since: sensor_items(app, since), lambda: app._burst_id - 1, differs, progress)
        with app._dsp_lock:
            oldest = next(iter(app.bursts), None)
        lost = (oldest or 0) - 1 - int(a.get("since", h.cursor))
        if lost > 0:
            out["lost"] = f"{lost} older transmissions are not kept any more"
        if not out["ok"] and not out.get("reception_stopped"):
            e = out["energy_seen"]
            out["hint"] = ("transmissions arrived, but not enough like the ones expected: see others and why_not, and sensors_inspect" if out.get("others") or out["received"]
                           else "nothing was transmitted in the captured band: check that the device transmits, its frequency and the antenna; spectrum can look wider" if e is None
                           else "there was a signal, but not a burst of pulses: check modulation, min_pulses, burst_gap_ms and squelch_db; if the device is very close, lower gain_db")
        return out

    async def t_sensors_inspect(self, a, progress, base):
        h = self._hold("ism", a, "sensors_listen")
        app, bid = h.app, int(a["burst_id"])

        def work():
            with app._dsp_lock:
                return app._burst_detail(bid, True)
        det, tried = await asyncio.get_running_loop().run_in_executor(None, work)
        tr = det["train"] or {}
        root = f"{base}/{app.id}/api/bursts/{bid}"
        out = {"burst_id": bid, "t": _round(det["t"], 3), "freq_hz": round(det["freq_hz"]), "modulation": det["mode"], "snr_db": _round(det["snr_db"]),
               "duration_ms": det["duration_ms"], "guess": _guess(det["guess"], 40), "pulses_us": [round(x) for x in tr.get("pulses", [])[:300]],
               "gaps_us": [round(x) for x in tr.get("gaps", [])[:300]],
               "accepted_by": [{k: r.get(k) for k in ("model", "id", "channel", "fields", "mic")} for r in tried["decoded"][:12]],
               "links": {"pulses": f"{root}.ook", "json": f"{root}.json", **({"iq_cu8": f"{root}.cu8"} if det["has_iq"] else {})}}
        pic = []
        if det["trace"] and a.get("image", True):
            pic = [png.block(png.plot(np.array(det["trace"], np.float32)))]
            out["picture"] = (f"{'frequency (kHz)' if det['trace_kind'] == 'freq_khz' else 'level (dB)'} over {len(det['trace']) * det['trace_dt_us'] / 1000:.1f} ms, "
                              f"from {min(det['trace']):.0f} to {max(det['trace']):.0f}")
        return [text(_plain(out))] + pic

    # ---- spectrum
    async def t_spectrum(self, a, progress, base):
        lo, hi, sec = float(a["start_hz"]), float(a["stop_hz"]), float(a.get("seconds") or 3.0)
        if hi - lo < 1000:
            raise ToolError("stop_hz must be at least 1 kHz above start_hz")
        thr = float(a.get("threshold_db") or 10.0)
        h = next((h for h in self.holds.values() if h.covers(lo, hi)), None)
        if h is not None and "gain_db" not in a and "bin_hz" not in a:
            lines, start, step = await self._watch(h, lo, hi, sec, progress)
            src = h.app
        else:
            async with self._lock:
                lines, start, step = await self._sweep(a, lo, hi, sec, progress)
            src = self.apps["sweep"]
        found, noise = find_signals(lines, start, step, thr)
        out = {"start_hz": round(start), "stop_hz": round(start + (lines.shape[1] - 1) * step), "bin_hz": round(step, 1), "looks": len(lines), "seconds": sec,
               "measured_with": src.title, "noise_db": _round(noise, 1), "signals": found[:40], "signals_total": len(found)}
        if len(lines) < 5:
            out["note"] = "few looks: a short transmission can be missed. Use a narrower range or more seconds"
        pic = []
        if a.get("image", True):
            top = lines.max(axis=0)
            pic = [png.block(np.concatenate([png.plot(top), png.heat(lines, height=240)]))]
            out["picture"] = f"top: strongest level of each frequency, {top.min():.0f} to {top.max():.0f} dB; below: time downwards"
        return [text(out)] + pic

    async def _gather(self, h: Hold, enough, limit: float, progress) -> list[bytes]:
        if h.lines is not None:
            raise ToolError("another spectrum measurement is in progress on the same receiver")
        h.lines, h.busy, t0 = collections.deque(), h.busy + 1, time.monotonic()
        try:
            while not enough(h.lines, time.monotonic() - t0):
                if h.ended or not h.app.status().get("running"):
                    raise ToolError(f"reception stopped: {h.app.status().get('error') or h.ended or 'unknown reason'}")
                if time.monotonic() - t0 > limit:
                    break
                progress(round(time.monotonic() - t0, 1), limit, f"{len(h.lines)} looks")
                await asyncio.sleep(POLL)
            return list(h.lines)
        finally:
            h.lines = None
            h.busy -= 1
            h.touch()

    async def _watch(self, h: Hold, lo, hi, sec, progress):
        raw = [spectrum_db(f) for f in await self._gather(h, lambda q, t: t >= sec, sec, progress)]
        raw = [r for r in raw if raw[-1][:2] == r[:2]]
        if not raw:
            raise ToolError("the receiver gives no spectrum")
        center, fs, db = raw[-1]
        n = len(db)
        freqs = center + (np.arange(n) - n // 2) * fs / n
        i = np.flatnonzero((freqs >= lo) & (freqs <= hi))
        return np.stack([r[2][i] for r in raw]), float(freqs[i[0]]), fs / n

    async def _sweep(self, a, lo, hi, sec, progress):
        app = self.apps.get("sweep")
        if app is None:
            raise ToolError("the spectrum analyzer is not available in this WebSDR")
        running = bool(app.status().get("running"))
        before = (dict(app.rng), dict(app.sw), app._paused)
        h = None
        try:
            app._set_range({"start_hz": lo, "stop_hz": hi, "bin_hz": float(a.get("bin_hz") or min(1e6, max(200.0, (hi - lo) / 1000)))})
            if "gain_db" in a:
                app._set_sweep({"gain": a["gain_db"]})
            if not running:
                self._displaced(app, lo, bool(a.get("take_over")))
                await app.activate()
            else:
                await app._rebalance()
            app._paused = False
            h = Hold(app, not running, lambda _h: None)
            app._broadcast_state()
            plan = app.plan

            def mine(q):
                return [f for f in q if abs(_W.unpack_from(f)[2] - plan.start_hz) < 1 and _W.unpack_from(f)[4] == plan.nbins]
            frames = mine(await self._gather(h, lambda q, t: t >= sec and len(mine(q)) >= 3, sec + 30.0, progress))
            if not frames:
                raise ToolError("no sweep was finished in time: use a narrower range or a larger bin_hz")
            if len(frames) > 2:
                frames = frames[1:]                            # the first one may have been under way when the range changed
            return np.stack([np.frombuffer(f, np.uint8, plan.nbins, _W.size) * 0.5 - 130.0 for f in frames]), plan.start_hz, plan.bin_hz
        finally:                                               # the user finds the analyzer as it was
            if h is not None:
                await h.end("measured")
            app.rng, app.sw, app._paused = before
            app._set_range(dict(app.rng))
            if running:
                await app._rebalance()
                app._broadcast_state()

    # ---- the other decoders
    async def t_decoder_listen(self, a, progress, base):
        kind = a["decoder"]
        app = self._app(kind, a)
        if "freq_hz" in a and kind not in _FREQ:
            raise ToolError(f"{kind} always listens on its own frequency: leave freq_hz out")
        f = float(a["freq_hz"]) if "freq_hz" in a else None

        async def configure(running: bool) -> None:
            hw = {k: a[n] for k, n in (("gain", "gain_db"), ("ppm", "ppm")) if n in a}
            if hw and running:
                await app._command(None, {"type": "hardware", **hw}) if kind in ("aprs", "adsb") else await app.set_hardware(**hw)
            elif hw:
                app.hw.update(hw)
            if f is None:
                return
            if kind == "aprs":
                await app._channel({"freq_hz": f})
            elif kind == "dmr":
                await app.command(None, {"type": "channel", "freq_hz": f})
            else:
                await app.set_hardware(center_hz=f)
        saved = tuple(n for n in ("hw", "ch") if isinstance(getattr(app, n, None), dict))
        async with self._lock:
            h = await self._start(app, a, f or app.hw.get("center_hz") or 0.0, configure, saved, lambda: app.status().get("running"))
            h.keep = _KEEP[kind]
            if kind == "adsb":
                await app._command(h.client, {"type": "raw", "enabled": True})
        h.cursor = h.seq
        return {"listening": True, "app": app.id, "cursor": h.cursor, "settings": self._settings(app), "receiver": self._where(app), "viewers": len(app.clients) - 1}

    async def t_decoder_messages(self, a, progress, base):
        kind = a["decoder"]
        h = self._hold(kind, a, "decoder_listen")
        m = a.get("match") or {}
        out = await self._collect(h, a, lambda since: [x for x in h.log if x["id"] > since], lambda: h.seq, lambda x: mismatch(x, m), progress)
        if kind == "adsb":
            planes = (h.latest.get("aircraft") or {}).get("aircraft", [])
            out["aircraft"] = [{k: v for k, v in p.items() if k not in ("trail", "alt_hist")} for p in planes[:50]]
        return out


def _plain(o):
    """numpy scalars -> Python; NaN -> None."""
    if isinstance(o, dict):
        return {str(k): _plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_plain(v) for v in o]
    if isinstance(o, np.ndarray):
        return _plain(o.tolist())
    if isinstance(o, np.generic):
        o = o.item()
    return None if isinstance(o, float) and not math.isfinite(o) else o
