"""Hub: channels, call table, event feed and per-client listening state (cursors, pacing, auto-switch)."""
from __future__ import annotations

import threading
import time
from collections import deque

import numpy as np

from .store import SAMPLE_RATE, ChannelBuffer

CHUNK = 0.1            # seconds of audio per chunk handed to the transport
LEAD = 0.4             # how far ahead of real time a client is fed
ACTIVE_WINDOW = 1.5    # a channel is "active" if audio was published this recently
TIMELINE_WINDOW = 600.0
ENDED_LABEL_GRACE = 5.0   # an ended call still labels audio that is decoded just after its release
FEED_MAX = 300
CALLS_MAX = 100
CALLS_IN_STATE = 30
AUTO_MIN_UNHEARD = 0.3

_TS_BITS = ((8, 1), (4, 2), (2, 3), (1, 4))   # timeslot_assigned bitmask -> TN


class Listener:
    """State of one browser client. Used from a single (asyncio) thread."""

    def __init__(self, hub: "Hub", join: float):
        self.hub = hub
        self.join = join
        self.current: str | None = None
        self.auto = True                      # follow the calls by default: nothing to click to start listening
        self.auto_silence = 5.0
        self.hold = False                     # True after an explicit Stop: do not pick a channel by itself
        self.paused = False
        self.gen = 0
        self._cursors: dict[str, float] = {}
        self._origin: float | None = None     # wall time at which the current run of chunks started playing
        self._sent = 0.0                      # seconds of audio sent in this run
        self._chunks: list[tuple[float, float, float]] = []   # (run offset, cursor before, duration)
        self._quiet_ref = join                # wall time at which silence on the current channel began
        self._last_audio = -1e9

    # ---- cursors -------------------------------------------------------------------------------
    def cursor(self, ch: str) -> float:
        return self._cursors.get(ch, self.join)

    def _reset_run(self) -> None:
        self._origin, self._sent, self._chunks = None, 0.0, []

    def _flush(self, now: float) -> None:
        """Discontinuity: audio already sent but not yet played is discarded, so rewind the cursor to the playhead."""
        if self.current is not None and self._origin is not None and self._chunks:
            played = min(max(now - self._origin, 0.0), self._sent)
            if played < self._sent:
                for off, cb, dur in self._chunks:
                    if off <= played < off + dur + 1e-9:
                        self._cursors[self.current] = cb + (played - off)
                        break
        self._reset_run()
        self.gen += 1
        self._quiet_ref = now

    # ---- commands ------------------------------------------------------------------------------
    def select(self, ch: str | None, from_: str = "backlog") -> None:
        now = self.hub.wall()
        self._flush(now)
        self.current = ch
        if ch is not None:
            self.hold = False
            buf = self.hub._buffer(ch)
            if from_ == "live":
                le = buf.live_end()
                if le > 0:
                    self._cursors[ch] = le
        self._quiet_ref = now

    def seek(self, ch: str, t: float) -> None:
        now = self.hub.wall()
        self._flush(now)
        self.hub._buffer(ch)
        self._cursors[ch] = max(0.0, float(t))
        self.current = ch
        self._quiet_ref = now

    def back(self, seconds: float) -> None:
        if self.current is None:
            return
        now = self.hub.wall()
        self._flush(now)
        self._cursors[self.current] = max(0.0, self.cursor(self.current) - float(seconds))

    def live(self) -> None:
        if self.current is not None:
            self.select(self.current, "live")

    def set_auto(self, enabled: bool, silence: float | None = None) -> None:
        if enabled and not self.auto:
            self._quiet_ref = max(self._quiet_ref, self.hub.wall())
        self.auto = bool(enabled)
        if self.auto:
            self.hold = False
        if silence is not None:
            self.auto_silence = max(0.5, float(silence))

    def set_paused(self, paused: bool) -> None:
        paused = bool(paused)
        if paused == self.paused:
            return
        now = self.hub.wall()
        if paused:
            self._flush(now)
        else:
            self.gen += 1
            self._reset_run()
            self._quiet_ref = now
        self.paused = paused

    def mark_heard(self, ch: str | None) -> None:
        targets = [ch] if ch is not None else self.hub.channel_ids()
        for c in targets:
            le = self.hub._buffer(c).live_end()
            if le > 0:
                self._cursors[c] = le
        if self.current is not None and (ch is None or ch == self.current):
            self._flush(self.hub.wall())
            le = self.hub._buffer(self.current).live_end()
            if le > 0:
                self._cursors[self.current] = le

    def playing(self, now: float) -> bool:
        return self.current is not None and not self.paused and now - self._last_audio < 0.5

    # ---- playback ------------------------------------------------------------------------------
    def poll(self, now: float) -> list[tuple[str, float, np.ndarray]]:
        if self.paused:
            return []
        if self.current is None:
            if not self.auto or self.hold or not self._pick_channel(now):
                return []
        out = self._drain(now)
        if not out and self.auto and self._try_auto_switch(now):
            out = self._drain(now)
        return out

    def _drain(self, now: float) -> list[tuple[str, float, np.ndarray]]:
        ch = self.current
        buf = self.hub._buffer(ch)
        out: list[tuple[str, float, np.ndarray]] = []
        if self._origin is not None and now - self._origin > self._sent:   # client ran dry: start a fresh run
            self._reset_run()
        for _ in range(64):
            lead = (self._sent - (now - self._origin)) if self._origin is not None else 0.0
            if lead >= LEAD:
                break
            cur = self.cursor(ch)
            pcm, nxt = buf.read(cur, CHUNK)
            if pcm is None:
                break
            if self._origin is None:
                self._origin, self._sent, self._chunks = now, 0.0, []
            dur = len(pcm) / SAMPLE_RATE
            self._chunks.append((self._sent, cur, dur))
            self._chunks = self._chunks[-16:]
            out.append((ch, cur, pcm))
            self._cursors[ch] = nxt
            self._sent += dur
            self._last_audio = now
            self._quiet_ref = self._origin + self._sent     # silence starts when the last chunk finishes playing
        return out

    def _pick_channel(self, now: float, exclude: str | None = None) -> str | None:
        """Channel whose oldest unheard audio is the oldest (None if nothing is waiting)."""
        best, best_t = None, None
        for other in self.hub.channel_ids():
            if other == exclude:
                continue
            b = self.hub._buffer(other)
            cur = self.cursor(other)
            if b.unheard(cur) > AUTO_MIN_UNHEARD:
                t = b.first_unheard_start(cur)
                if t is not None and (best_t is None or t < best_t):
                    best, best_t = other, t
        if best is None:
            return None
        self._flush(now)
        self.current = best
        self._quiet_ref = now
        return best

    def _try_auto_switch(self, now: float) -> bool:
        ch = self.current
        if now - self._quiet_ref < self.auto_silence:
            return False
        if self.hub._buffer(ch).unheard(self.cursor(ch)) > 1e-3:
            return False
        return self._pick_channel(now, exclude=ch) is not None


class Hub:
    def __init__(self, carrier: str = "", retention: float = 1800.0, clock=time.time):
        self.carrier = carrier
        self.retention = retention
        self.clock = clock
        self._lock = threading.RLock()
        self._buffers: dict[str, ChannelBuffer] = {}
        self._last_pub: dict[str, float] = {}
        self._calls: dict[int, dict] = {}
        self._tn_call: dict[int, int] = {}
        self._feed: deque = deque(maxlen=FEED_MAX)
        self._feed_total = 0
        self._net: dict = {}
        self._listeners: set[Listener] = set()

    def wall(self) -> float:
        return self.clock()

    # ---- channels ------------------------------------------------------------------------------
    def _buffer(self, ch: str) -> ChannelBuffer:
        with self._lock:
            b = self._buffers.get(ch)
            if b is None:
                b = self._buffers[ch] = ChannelBuffer(self.retention)
            return b

    def channel_ids(self) -> list[str]:
        with self._lock:
            return sorted(self._buffers)

    def buffer(self, ch: str) -> "ChannelBuffer | None":
        """The audio buffer of an existing channel, or None (does not create channels)."""
        with self._lock:
            return self._buffers.get(ch)

    # ---- producer side -------------------------------------------------------------------------
    def _call_for_tn(self, tn: int, active_only: bool = False) -> dict | None:
        cid = self._tn_call.get(tn)
        c = self._calls.get(cid) if cid is not None else None
        if c is None:
            return None
        if c["state"] == "ended" and (active_only or self.clock() - c.get("ended_t", 0) > ENDED_LABEL_GRACE):
            return None
        return {"call_id": c["call_id"], "group": c["group"], "talker": c["talker"], "encrypted": c["encrypted"]}

    def publish_audio(self, tn: int, sid: str, start: float, pcm, **kw) -> None:
        ch = f"TS{int(tn)}"
        with self._lock:
            if "call" not in kw:
                call = self._call_for_tn(int(tn))
                kw["call"] = call            # None keeps a label the segment already has
            buf = self._buffer(ch)
            buf.publish(sid, start, pcm, **kw)
            if (pcm is not None and len(pcm)) or kw.get("ok") is False:
                self._last_pub[ch] = self.clock()
            buf.prune(self.clock())

    def on_event(self, ev) -> None:
        kind = ev.kind
        with self._lock:
            if kind != "traffic":
                self._feed.append({"type": "event", "t": ev.t, "kind": kind, "text": ev.text})
                self._feed_total += 1
            data = getattr(ev, "data", None) or {}
            if kind == "call" and data.get("cmce"):
                self._on_cmce(data, ev.t)

    def _on_cmce(self, d: dict, t: float) -> None:
        name, cid = d["cmce"], d.get("call_id")
        if cid is None or name not in ("D-SETUP", "D-CONNECT", "D-TX-GRANTED", "D-RELEASE"):
            return
        c = self._calls.get(cid)
        if c is not None and name == "D-SETUP" and c["state"] == "ended":
            # the network reuses call identifiers: a new set-up on an ended call is a new call
            del self._calls[cid]
            for tn, owner in list(self._tn_call.items()):
                if owner == cid:
                    del self._tn_call[tn]
            c = None
        if c is None:
            c = self._calls[cid] = {"t": t, "call_id": cid, "group": None, "caller": None, "talker": None,
                                    "encrypted": False, "tn": None, "tns": [], "state": "active"}
            while len(self._calls) > CALLS_MAX:
                self._calls.pop(next(iter(self._calls)))
        if name == "D-RELEASE":
            c["state"], c["ended_t"] = "ended", self.clock()
            return
        c["state"] = "active"
        c.pop("ended_t", None)
        if d.get("ssi") is not None:
            c["group"] = d["ssi"]
        if name in ("D-SETUP", "D-CONNECT") and "encryption_flag" in d:
            c["encrypted"] = bool(d["encryption_flag"])
        if name == "D-SETUP" and d.get("calling_party_ssi") is not None:
            c["caller"] = c["talker"] = d["calling_party_ssi"]
        if name == "D-TX-GRANTED" and d.get("transmitting_party_ssi") is not None:
            c["talker"] = d["transmitting_party_ssi"]
        mask = d.get("timeslot_assigned")
        if mask:
            tns = [tn for bit, tn in _TS_BITS if mask & bit]
            if tns:
                c["tns"], c["tn"] = tns, tns[0]
                for tn in tns:
                    self._tn_call[tn] = cid

    def set_net(self, net: dict) -> None:
        with self._lock:
            self._net = dict(net)

    # ---- consumer side -------------------------------------------------------------------------
    def new_listener(self) -> Listener:
        l = Listener(self, self.clock())
        with self._lock:
            self._listeners.add(l)
        return l

    def remove_listener(self, l: Listener) -> None:
        with self._lock:
            self._listeners.discard(l)

    def events_since(self, idx: int) -> tuple[list[dict], int]:
        with self._lock:
            first = self._feed_total - len(self._feed)
            start = max(idx, first)
            return list(self._feed)[start - first:], self._feed_total

    def snapshot(self, l: Listener) -> dict:
        now = self.clock()
        with self._lock:
            net = {"synced": False, "mode": "?", "mcc": None, "mnc": None, "cc": None, "la": None,
                   "freq_hz": None, "encryption": None, "bursts_ok": 0, "bursts_bad": 0, "traffic_slots": 0,
                   "freq_error_hz": 0.0, "source": "", "carrier": self.carrier}
            net.update(self._net)
            channels = []
            for ch in sorted(self._buffers):
                buf = self._buffers[ch]
                tn = int(ch[2:]) if ch[2:].isdigit() else None
                cur = l.cursor(ch)
                live_end = buf.live_end()
                channels.append({
                    "id": ch, "label": ch,
                    "active": now - self._last_pub.get(ch, -1e9) < ACTIVE_WINDOW,
                    "call": self._call_for_tn(tn, active_only=True) if tn is not None else None,
                    "live_end": live_end,
                    "unheard": buf.unheard(cur),
                    "cursor": cur,
                    "segments": buf.timeline(now - TIMELINE_WINDOW),
                })
            cur_ch = l.current
            if cur_ch is not None:
                pc = l.cursor(cur_ch)
                behind = max(0.0, self._buffer(cur_ch).live_end() - pc)
            else:
                pc, behind = 0.0, 0.0
            player = {"channel": cur_ch, "cursor": pc, "behind": behind, "playing": l.playing(now),
                      "paused": l.paused, "auto": l.auto, "auto_silence": l.auto_silence}
            recent = sorted(self._calls.values(), key=lambda c: c["t"], reverse=True)[:CALLS_IN_STATE]
            calls = [{"t": c["t"], "call_id": c["call_id"], "group": c["group"], "caller": c["caller"],
                      "talker": c["talker"], "encrypted": c["encrypted"], "tn": c["tn"], "state": c["state"]}
                     for c in recent]
        return {"type": "state", "now": now, "net": net, "channels": channels, "player": player, "calls": calls}
