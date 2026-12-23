"""What happens on the two slots: calls, data packets, control messages and voice, from the bursts of ``dsp.Framer``.

``Link.handle`` / ``Link.poll`` return the JSON messages for the clients:

* ``call``    {event: start | update | end, call}
* ``event``   {id, t, slot, kind, name, text, n, ...}: the same id again when a repeated message only raises its count ``n``
* ``message`` {id, t, slot, src, dst, group, text, format, n}
"""
from __future__ import annotations

import collections
import logging

import numpy as np

from . import coding as C
from . import parser as P
from .dsp import Burst
from .voice import RATE, frame_errors, voice_frames

log = logging.getLogger("websdr.dmr")

MAX_CALLS, MAX_EVENTS, MAX_MESSAGES = 1000, 500, 500
VOICE_TIMEOUT = 0.7                # s without a good voice burst: the call is over
PENDING = 84                       # voice bursts kept while it is not known whether the call is encrypted (5 s)
MAX_CALL_AUDIO = 1800 * RATE       # samples kept for the recording of one call
MODES = {"BS": "repeater", "MS": "simplex", "TS1": "direct", "TS2": "direct"}


class _Slot:
    def __init__(self, n: int) -> None:
        self.n = n
        self.call: dict | None = None
        self.last = 0.0            # signal time of the last burst
        self.last_voice = 0.0
        self.doing = ""            # voice, data, control, idle
        self.first: list[Burst] = []            # voice bursts not yet confirmed as a call
        self.other = 0             # non-voice bursts in a row during a call
        self.frag: dict[int, np.ndarray] = {}
        self.cand: bytes | None = None         # an embedded LC that contradicts the call, waiting for a second one
        self.alias = P.AliasAssembler()
        self.clear: bool | None = None         # None: not known yet, False: encrypted or unknown service
        self.pending: collections.deque = collections.deque(maxlen=PENDING)
        self.hold: list[np.ndarray] = []       # bursts without a readable sync or embedded field
        self.voc = None
        self.pcm: list[np.ndarray] = []
        self.nsamp = 0
        self.packet: dict | None = None
        self.mbc: bytes | None = None


class Link:
    def __init__(self, vocoder=None, freq_hz: float = 0.0, t0: float = 0.0) -> None:
        self.vocoder, self.freq_hz, self.t0 = vocoder, freq_hz, t0
        self.on_call_audio = None
        self.calls: collections.deque = collections.deque(maxlen=MAX_CALLS)        # finished ones
        self.events: collections.deque = collections.deque(maxlen=MAX_EVENTS)
        self.messages: collections.deque = collections.deque(maxlen=MAX_MESSAGES)
        self.live: dict[int, list[np.ndarray]] = {1: [], 2: []}                    # audio not yet sent to the listeners
        self._id = 0
        self.level_db: float | None = None
        self.reset()

    def close(self, why: str) -> list[dict]:
        """End the calls in progress."""
        return [m for s in self.slots.values() if s.call is not None for m in self._end(s, why)]

    def reset(self) -> None:
        """Another channel: forget the signal, keep the history."""
        self.slots = {1: _Slot(1), 2: _Slot(2)}
        self.quality: collections.deque = collections.deque(maxlen=40)
        self.cc = -1
        self.mode = ""
        self.site: dict | None = None
        self.activity: dict | None = None
        self.last = None                      # latest Burst
        self.stats = {"bursts": 0, "crc_ok": 0, "crc_bad": 0}
        self._slc: list = []
        self._slc_t = -9.0
        self._recent: collections.OrderedDict = collections.OrderedDict()

    def _new_id(self) -> int:
        self._id += 1
        return self._id

    def ber(self) -> float | None:
        n = sum(q[1] for q in self.quality)
        return sum(q[0] for q in self.quality) / n if n else None

    # ---- log
    def _event(self, b: Burst, kind: str, name: str, text: str, key=None, **more) -> list[dict]:
        t = self.t0 + b.t
        key = (b.slot, kind, name, text if key is None else key)
        old = self._recent.get(key)
        if old and t - old["t_last"] < 10:
            old.update(n=old["n"] + 1, t_last=t, text=text, **more)
            if old["n"] < 4 or t - old["_sent"] >= 1:
                old["_sent"] = t
                return [self._public(old)]
            return []
        e = {"type": "event", "id": self._new_id(), "t": t, "t_last": t, "slot": b.slot, "kind": kind, "name": name, "text": text,
             "cc": b.cc, "n": 1, **more, "_sent": t}
        self.events.append(e)
        self._recent[key] = e
        while len(self._recent) > 32:
            self._recent.popitem(last=False)
        return [self._public(e)]

    @staticmethod
    def _public(d: dict) -> dict:
        return {k: v for k, v in d.items() if k[0] != "_"}

    # ---- input
    def handle(self, b: Burst) -> list[dict]:
        s = self.slots[b.slot]
        out: list[dict] = []
        self.last, self.mode = b, MODES[b.kind]
        self.stats["bursts"] += 1
        if b.cc >= 0:
            self.cc = b.cc
        for c in b.cach:
            out += self._short_lc(b, *c)
        s.last = b.t
        if b.voice >= 0:
            out += self._voice(s, b)
        else:
            s.first = []
            out += self._data(s, b)
        if b.nbits:
            self.quality.append((b.errs, b.nbits))
            if s.call is not None:
                s.call["_errs"] += b.errs
                s.call["_bits"] += b.nbits
        return out

    def poll(self, now: float, lost=()) -> list[dict]:
        """End what has timed out; ``now``: signal time, ``lost``: slots whose signal has gone."""
        out = []
        for s in self.slots.values():
            if s.call is not None and (now - s.last_voice > VOICE_TIMEOUT or s.n in lost):
                out += self._end(s, "signal lost")
            if s.packet is not None and now - s.packet["t"] > 3:
                s.packet = None
            if now - s.last > 1:
                s.doing = ""
        return out

    # ---- calls
    def _start(self, s: _Slot, b: Burst, t: float, late: bool) -> None:
        s.call = {"id": self._new_id(), "slot": s.n, "t_start": self.t0 + t, "t_end": None, "duration": 0.0, "cc": b.cc, "mode": self.mode,
                  "freq_hz": self.freq_hz, "group": None, "dst": None, "src": None, "alias": None, "emergency": False, "broadcast": False,
                  "encrypted": None, "alg": None, "key_id": None, "late_entry": late, "gps": None, "lc": None, "ber": None,
                  "level_db": self.level_db, "offset_hz": round(b.offset), "audio_s": 0.0, "end": None, "_errs": 0, "_bits": 0, "_t": t}
        s.last_voice = t
        s.other = 0
        s.frag, s.cand, s.clear, s.voc, s.pcm, s.nsamp, s.hold = {}, None, None, None, [], 0, []
        s.pending.clear()
        s.alias = P.AliasAssembler()

    def _end(self, s: _Slot, why: str) -> list[dict]:
        c, s.call = s.call, None
        c["end"] = why
        c["duration"] = round(max(0.0, s.last_voice - c["_t"]), 2)
        c["t_end"] = c["t_start"] + c["duration"]
        c["audio_s"] = round(s.nsamp / RATE, 2)
        c["ber"] = round(c["_errs"] / c["_bits"], 4) if c["_bits"] else None
        done = self._public(c)
        self.calls.append(done)
        s.pending.clear()
        if s.pcm and self.on_call_audio is not None:
            try:
                self.on_call_audio(dict(done), np.concatenate(s.pcm), RATE)
            except Exception:
                log.exception("on_call_audio failed")
        s.pcm = []
        return [{"type": "call", "event": "end", "call": done}]

    def _update(self, s: _Slot, event: str = "update") -> list[dict]:
        c = s.call
        c["duration"] = round(max(0.0, s.last_voice - c["_t"]), 2)
        c["ber"] = round(c["_errs"] / c["_bits"], 4) if c["_bits"] else None
        return [{"type": "call", "event": event, "call": self._public(c)}]

    def _lc(self, s: _Slot, b: Burst, lc: bytes, embedded: bool) -> list[dict]:
        """A full link control that passed its check."""
        d = P.parse_lc(lc)
        c, out = s.call, []
        kind = d["type"]
        if kind == "voice":
            who = (d["group"], d["dst"], d["src"])
            if c is not None and c["dst"] is not None and who != (c["group"], c["dst"], c["src"]):
                if embedded and s.cand != lc:                          # one damaged LC must not split a call
                    s.cand = lc
                    return []
                out += self._end(s, "new call")
                c = None
            if c is None:
                self._start(s, b, b.t, embedded)
                c = s.call
                out += self._update(s, "start")
            s.cand = None
            new = c["dst"] is None
            before = (c["encrypted"], c["emergency"])
            c.update(group=d["group"], dst=d["dst"], src=d["src"], emergency=c["emergency"] or d["emergency"], broadcast=d["broadcast"],
                     encrypted=bool(c["encrypted"] or d["encrypted"]))
            self._privacy(s)
            if new or before != (c["encrypted"], c["emergency"]):
                out += self._update(s)
            return out
        if embedded and c is not None and kind == "alias":
            text = s.alias.feed(d["block"], d["data"])
            if text and text != c["alias"]:
                c["alias"] = text
                return self._update(s)
            return []
        if embedded and c is not None and kind == "gps":
            g = {k: d[k] for k in ("lat", "lon", "error_m")}
            if g != c["gps"] and (g["lat"] or g["lon"]):
                c["gps"] = g
                return self._update(s)
            return []
        if kind in ("protected", "unknown") and not embedded:          # a header we cannot read: a call, but whose?
            if c is None:
                self._start(s, b, b.t, False)
                out += self._update(s, "start")
            s.call["lc"] = d["hex"]
            s.clear = False
            s.pending.clear()
        if kind == "data_terminator":
            return out
        return out + self._event(b, "lc", f"LC 0x{d['flco']:02X} {P.fid_name(d['fid'])}" + (" protected" if kind == "protected" else ""),
                                 d["hex"], key=d["hex"][:4] if embedded else None)

    def _privacy(self, s: _Slot) -> None:
        if s.call["encrypted"]:
            s.clear = False
            s.pending.clear()
            s.pcm, s.nsamp = [], 0
            self.live[s.n].clear()
        elif s.clear is None and s.call["dst"] is not None:
            s.clear = True
            self._decode(s, list(s.pending), late=True)
            s.pending.clear()

    # ---- voice
    def _voice(self, s: _Slot, b: Burst) -> list[dict]:
        out: list[dict] = []
        fr = voice_frames(b.bits)
        if b.sync or b.emb:
            e, n = frame_errors(fr)
            b.errs, b.nbits = b.errs + e, b.nbits + n
        if s.call is None:                                             # nothing but voice bursts: late entry
            if b.voice == 0 and b.sync:
                s.first = []
            elif not s.first or b.t - s.first[-1].t > 0.1:
                s.first = []
                return []
            s.first.append(b)
            if not b.sure or not b.emb:
                return []
            run, s.first = s.first, []
            self._start(s, b, run[0].t, True)
            out += self._update(s, "start")
            for x in run[:-1]:
                out += self._speech(s, x, voice_frames(x.bits))
        return out + self._speech(s, b, fr)

    def _speech(self, s: _Slot, b: Burst, fr: np.ndarray) -> list[dict]:
        """A voice burst of the current call."""
        out: list[dict] = []
        s.doing, s.other = "voice", 0
        if b.sync or b.emb:
            s.last_voice = b.t + 0.06
            if s.clear is None:
                s.pending.extend([*s.hold, fr])
            elif s.clear:
                self._decode(s, [*s.hold, fr])
            s.hold = []
        elif s.clear is not False:                                     # noise after an unterminated call, or a fade: the next bursts tell
            s.hold.append(fr)
        if b.voice == 0:
            s.frag = {}
        elif b.voice <= 4 and not (b.emb and b.lcss == 0):
            s.frag[b.voice] = b.bits[116:148]
            if b.voice == 4 and len(s.frag) == 4:
                lc, e = C.emb_lc_decode(np.concatenate([s.frag[i] for i in (1, 2, 3, 4)]))
                b.nbits += 128
                b.errs += e if lc is not None else 8
                if lc is not None:
                    out += self._lc(s, b, lc, True)
        if b.voice == 5:
            out += self._update(s)
        return out

    def _decode(self, s: _Slot, frames: list[np.ndarray], late: bool = False) -> None:
        v = self.vocoder
        if v is None or not v.available or not frames or s.clear is not True:
            return
        if s.voc is None:
            s.voc = v.new_state()
        pcm = np.asarray(v.decode(s.voc, np.concatenate(frames)), np.int16)
        if s.nsamp < MAX_CALL_AUDIO:
            s.pcm.append(pcm)
            s.nsamp += len(pcm)
            s.call["audio_s"] = round(s.nsamp / RATE, 2)
        self.live[s.n].append(pcm[-RATE // 2:] if late else pcm)       # late entry: listeners get only the last half second of the backlog

    # ---- data and control bursts
    def _check(self, b: Burst, ok: bool, errs: int) -> bool:
        self.stats["crc_ok" if ok else "crc_bad"] += 1
        b.errs, b.nbits = b.errs + (errs if ok else max(errs, 10)), b.nbits + 196
        return ok

    def _data(self, s: _Slot, b: Burst) -> list[dict]:
        out: list[dict] = []
        dt = b.dt
        if s.call is not None and dt not in (0, 1, 2):
            s.other += 1
            if s.other >= 2:
                out += self._end(s, "no terminator")
        if dt == 9:
            s.doing = "idle"
            return out
        if dt in (8, 10):
            return out + self._block(s, b, dt, None)
        if dt > 7:
            return out if not b.sure else out + self._event(b, "data", P.DT_NAMES[dt] if dt < len(P.DT_NAMES) else f"data type {dt}", C.to_bytes(b.info).hex(), key="")
        info, errs, clean = C.bptc_decode(b.info)
        p = C.to_bytes(info)
        if dt in (1, 2):
            s.doing = "voice"
            mask = C.MASK_LC_HEADER if dt == 1 else C.MASK_LC_TERM
            lc, fixed = C.rs129_decode(p[:9] + bytes(x ^ m for x, m in zip(p[9:], mask)))
            if fixed and not clean:
                lc = None
            self._check(b, lc is not None, errs)
            if dt == 1:
                if lc is not None:
                    out += self._lc(s, b, lc, False)
                    if s.call is not None:
                        s.last_voice = max(s.last_voice, b.t)
            elif s.call is not None:
                c = s.call
                if lc is not None and c["dst"] is None and (d := P.parse_lc(lc))["type"] == "voice":
                    c.update(group=d["group"], dst=d["dst"], src=d["src"])
                out += self._end(s, "terminator")
            return out
        if dt == 7:
            return out + self._block(s, b, dt, (p, errs))
        if dt == 5:
            ok = self._check(b, clean and C.crc16(p[:10]) == p[10] << 8 | p[11], errs)
            head, s.mbc = s.mbc, None
            if head is not None:
                out += self._csbk(s, b, head, p if ok and p[0] & 0x80 else b"")
            return out
        mask = {0: C.MASK_PI, 3: C.MASK_CSBK, 4: C.MASK_MBC, 6: C.MASK_DATA}[dt]
        if not self._check(b, clean and C.crc16(p[:10], mask) == p[10] << 8 | p[11], errs):
            return out
        if dt == 0:
            d = P.parse_pi(p)
            if s.call is None:
                self._start(s, b, b.t, True)
                out += self._update(s, "start")
            s.call.update(encrypted=True, alg=d.get("alg_name", f"0x{d['alg']:02X} {P.fid_name(d['fid'])}"), key_id=d.get("key_id"))
            s.last_voice = max(s.last_voice, b.t)
            self._privacy(s)
            return out + self._update(s)
        s.doing = "control" if dt in (3, 4) else "data"
        if dt == 3:
            return out + self._csbk(s, b, p, b"")
        if dt == 4:
            s.mbc = p
            return out
        h = P.parse_data_header(p)
        if h["dpf"] == 15:                                             # second header: what follows is the manufacturer's business
            if s.packet is not None:
                s.packet["proprietary"] = True
            return out + self._event(b, "data", f"proprietary header {P.fid_name(h['fid'])}", h["hex"])
        s.packet = {"h": h, "t": b.t, "blocks": {}, "n": 0, "bad": False, "proprietary": False} if h["blocks"] else None
        if h["dpf"] in (2, 3, 13):                                     # logged when complete
            return out
        who = f"{h['src']} to {'TG ' if h['group'] else ''}{h['dst']}" if "src" in h else ""
        return out + self._event(b, "data", h["name"], f"{who} {P.SAPS.get(h.get('sap'), '')} {h['hex']}".strip(), key=h["hex"], src=h.get("src"),
                                 dst=h.get("dst"))

    def _csbk(self, s: _Slot, b: Burst, p: bytes, ext: bytes) -> list[dict]:
        d = P.parse_csbk(p[:10], b.kind != "BS", ext)
        key = f"{d['src']}>{d['dst']}" if d["op"] == 0x3D and "src" in d else None
        return self._event(b, "csbk", d["name"], d["text"], key=key, src=d.get("src"), dst=d.get("dst"))

    def _block(self, s: _Slot, b: Burst, dt: int, half) -> list[dict]:
        """One rate 1/2, 3/4 or 1 block of a packet."""
        s.doing = "data"
        k = s.packet
        if dt == 7:
            p, errs = half
        elif dt == 8:
            info, _ = C.trellis_decode(np.concatenate((b.sym[:49], b.sym[83:])))
            p = C.to_bytes(info)
            errs = int(np.count_nonzero(C.trellis_encode(info) != _hard(np.concatenate((b.sym[:49], b.sym[83:])))))
        else:
            x = b.info
            p, errs = C.to_bytes(np.concatenate((x[:96], x[100:]))), 0
        if k is None:
            return [] if not b.sure else self._event(b, "data", P.DT_NAMES[dt], "block of a packet whose header was not received", key="")
        k["t"] = b.t
        k["n"] += 1
        h = k["h"]
        if h["confirmed"] and not k["proprietary"]:
            n, crc = p[0] >> 1, (p[0] & 1) << 8 | p[1]
            ok = C.crc9(p[2:], n, {7: C.MASK9_R12, 8: C.MASK9_R34, 10: C.MASK9_R1}[dt]) == crc
            self._check(b, ok, errs)
            if ok:
                k["blocks"][n] = p[2:]
        else:
            b.errs, b.nbits = b.errs + errs, b.nbits + 196
            k["blocks"][k["n"] - 1] = p
        if k["n"] < h["blocks"] - (1 if k["proprietary"] else 0):
            return []
        s.packet = None
        return self._packet(b, k)

    def _packet(self, b: Burst, k: dict) -> list[dict]:
        h = k["h"]
        who = {"src": h.get("src"), "dst": h.get("dst")}
        text = f"{h.get('src')} to {'TG ' if h.get('group') else ''}{h.get('dst')}"
        blocks = [k["blocks"][i] for i in sorted(k["blocks"])]
        data = b"".join(blocks)
        if k["proprietary"]:
            return self._event(b, "data", "proprietary packet", f"{text}, {len(data)} bytes {data[:100].hex()}", **who)
        if h["dpf"] not in (2, 3, 13, 14):
            return self._event(b, "data", f"{h['name']} data", f"{text}, {data[:100].hex()}", **who)
        if len(blocks) != h["blocks"] or C.crc32(data[:-4]) != data[-4:]:
            self.stats["crc_bad"] += 1
            return self._event(b, "data", f"{h['name']} with errors", f"{text}, {len(blocks)} of {h['blocks']} blocks, not shown", key=text, **who)
        self.stats["crc_ok"] += 1
        data = data[:max(0, len(data) - 4 - h["pad"])]
        r = P.parse_packet(h, data)
        if not r.get("text"):
            return self._event(b, "data", r["format"], f"{text} {r['detail']}", **who)
        t = self.t0 + b.t
        for m in reversed(self.messages):                              # a retransmission
            if t - m["t"] > 60:
                break
            if (m["src"], m["dst"], m["text"], m["slot"]) == (h["src"], h["dst"], r["text"], b.slot):
                m["n"] += 1
                return [dict(m)]
        m = {"type": "message", "id": self._new_id(), "t": t, "slot": b.slot, "src": h["src"], "dst": h["dst"], "group": h["group"],
             "text": r["text"], "format": r["format"], "cc": b.cc, "n": 1}
        self.messages.append(m)
        return [dict(m)]

    # ---- short LC of the CACH
    def _short_lc(self, b: Burst, q: float, at: int, tc: int, lcss: int, pay) -> list[dict]:
        if q - self._slc_t < 0.5:                                      # the same CACH seen from the burst before it
            return []
        gap = q - self._slc_t > 1.5
        self._slc_t = q
        if lcss == 1:
            self._slc = [pay]
            return []
        if gap or not self._slc or lcss == 0:
            self._slc = []
            return []
        self._slc.append(pay)
        if lcss == 3 and len(self._slc) < 4:
            return []
        fr, self._slc = self._slc, []
        if len(fr) != 4 or (x := C.short_lc_decode(np.concatenate(fr))) is None:
            return []
        d = P.parse_short_lc(x)
        if d["type"] == "activity":
            self.activity = {"t": self.t0 + b.t, "slots": d["activity"]}
        elif d["type"] == "system":
            self.site = d
        if d["type"] in ("system", "unknown"):
            return self._event(b, "slc", "short LC", d["text"])
        return []


def _hard(u: np.ndarray) -> np.ndarray:
    return np.where(u >= 0, 1, -1) * np.where(np.abs(u) >= 2, 3, 1)
