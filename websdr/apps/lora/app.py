"""LoRa app: one shared capture, one shared channel analysis (SF/BW detection, packets), many viewers.

Protocol on ``GET /ws`` (see docs/lora-rds-spec.md, section 2).

Server -> client JSON: ``state``, ``packet`` (event + ``id`` + ``airtime_ms``), ``symbols`` (symbols of one packet plus its
per-symbol dechirped spectra as base64 u8, ``n_syms`` x ``nbins`` row-major, 255 = peak, 0 = peak - 40 dB), ``capture``
(a finished IQ recording), ``probe`` (result of a bandwidth probe), ``cleared``, ``error``.
Binary frames (first byte = type):
  ``'S'`` full-capture spectrum, identical to the FM app;
  ``'C'`` ``[u8][f32 fs_ch][u16 nbins][nbins x u8]`` channel spectrum line (one short FFT, dB = -130 + v*0.5, fftshift),
          ~100 lines/s; the FFT length depends on the SF (64/128/256) so chirps show up as diagonals;
  ``'D'`` ``[u8][u8 sf][u16 nbins][nbins x u8]`` dechirped FFT of one symbol-long window (nbins = 2**sf), v = 0 at the median
          level and 255 at +40 dB. The windows are free running (not aligned to symbol boundaries): a symbol straddling two
          windows shows two peaks. Idle (noise) windows are rate limited.
Client -> server JSON: ``hardware``, ``channel`` {freq_hz?, bw?}, ``sf`` {sf: "auto"|7..12}, ``sync`` {sync_word: null|int},
``multi`` {plan | channels: [Hz] | null, direction?: "up"|"down"|"both", follow?} (all the channels of a plan at once, ``gateway.py``; null
goes back to one channel), ``focus`` {freq_hz} (which of them the channel views show; it also turns ``follow`` off),
``get_packet`` {id}, ``clear``, ``record`` {seconds}, ``probe_bw``,
``get_chirps`` {id: int|"live", res?: "low"|"med"|"high", dechirp?: bool} -> JSON ``chirps`` message (same body as
``GET api/packets/<id>/chirps?res=&dechirp=``, ``GET api/chirps/live`` for the packet in progress): a time-frequency
spectrogram (u8 base64, ``rows`` x ``cols`` row-major, row 0 = lowest frequency) of the retained channel IQ of the packet,
with the packet layout (preamble/sync/SFD/header/payload) in samples relative to the first column window.

Debug extension (docs/lora-debug.md): ``phy_options`` {iq_inverted, ldro, implicit}, ``debug_keys`` {lorawan, app_keys, mesh},
``debug_list``, ``debug_get`` {id, ignore_crc}, ``debug_decode`` {id, explicit, length, cr, crc, ldro, sf, inverted},
``debug_autotry`` {id, iq}, ``mesh_get``, ``mesh_reset``; server -> client ``debug_list``, ``debug_detail``, ``debug_update``,
``debug_decode``, ``debug_autotry``, ``mesh``. Packet events carry ``debug`` (layered analysis). Keys live in server memory only.
"""
from __future__ import annotations

import asyncio
import base64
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
from ...device import DeviceError, TuningRefused
from ..base import SdrApp
from ..fm.dsp import NBINS, SpectrumAnalyzer
from . import debug as dbg
from . import gateway, lorawan, meshtastic
from .dsp import SF_RANGE, ChannelFilter, Detector, chirp_stft, downchirp
from .phy import airtime_ms, decode_packet

log = logging.getLogger("websdr.lora")

STATIC_DIR = Path(__file__).parent / "static"
SAMPLE_RATES = (1024000, 1920000, 2400000)
BANDWIDTHS = (125000, 250000, 500000)
SPECTRUM_FPS = 15
CHUNK_PER_SEC = 20                 # reader blocks per second
IDLE_SECONDS = 60.0
STATE_PERIOD = 0.25
USABLE_SPAN = 0.45
OVERSAMPLE = 2                     # fs_ch = OVERSAMPLE * BW
C_LINES_PER_SEC = 100
D_MAX_PER_SEC = 150
D_IDLE_PER_SEC = 10
D_PEAK_DB = 8.0                    # peak over median that counts as "signal" for a D window
MAX_PACKETS = 500
SPECTRA_KEPT = 40                  # packets whose spectra matrix is kept
MAX_RECORD_S = 20
MAX_CAPTURES = 3
RING_SECONDS = 1.5                 # raw IQ kept for the bandwidth probe
CH_RING_SAMPLES = 4_000_000        # rolling channel-rate IQ (complex64, 32 MB): source for packet slices and the live view
IQ_KEPT = 20                       # packets whose channel IQ is retained for the chirp view
IQ_KEPT_SAMPLES = 6_000_000        # ... and at most this many samples in total (48 MB)
LIVE_SYMBOLS = 40                  # window of the live chirp view
CHIRP_RES = ("low", "med", "high")
MIN_FREQ, MAX_FREQ = 1e6, 2.2e9
_SPEC_HDR = struct.Struct("<BdfH")
_C_HDR = struct.Struct("<BfH")
_D_HDR = struct.Struct("<BBH")


def _clean(o):
    """Recursively turn numpy scalars/arrays into plain JSON types."""
    if isinstance(o, dict):
        return {(k if isinstance(k, str) else str(int(k)) if isinstance(k, (int, np.integer)) else str(k)): _clean(v)
                for k, v in o.items()}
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
        self.ctl: collections.deque = collections.deque()               # JSON texts, never dropped
        self.spec: bytes | None = None                                  # latest spectrum only
        self.lines: collections.deque = collections.deque(maxlen=250)   # 'C' frames
        self.dfr: collections.deque = collections.deque(maxlen=400)     # 'D' frames
        self.wake = asyncio.Event()
        self.last_state = 0.0
        self.task: asyncio.Task | None = None


class LoraApp(SdrApp):
    id = "lora"
    title = "LoRa"
    icon = "〰️"
    description = "LoRa symbols, spreading factor and packets for development"

    def __init__(self, manager, **opts) -> None:
        super().__init__(manager, **opts)
        self.hw = {"center_hz": 868.1e6, "sample_rate": 1024000, "gain": None, "ppm": 0}
        self.ch = {"freq_hz": 868.1e6, "bw": 125000, "sf": "auto", "sync_word": None}
        # debug (docs/lora-debug.md): live PHY overrides and the key stores. Keys are kept in memory only.
        self.phy = {"iq_inverted": False, "ldro": None, "implicit": None}
        self.multi: dict | None = None        # {"plan", "channels", "direction", "follow"}: many channels at once; ``ch`` is the one being shown
        self._dbg_lock = threading.RLock()
        self.keys = lorawan.KeyStore()
        self.fcnt = lorawan.FCntTracker()
        self.mesh_channels: list = []
        self.mesh = meshtastic.MeshView()
        self.clients: set[Client] = set()
        self._snapshot: tuple[Client, ...] = ()
        self.device = None
        self.error: str | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._hw_lock = threading.Lock()
        self._dsp_lock = threading.RLock()
        self._act_lock: asyncio.Lock | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._analyzer = SpectrumAnalyzer(self.hw["sample_rate"], NBINS)
        self._running = False
        # channel analysis (protected by _dsp_lock)
        self._chf = None
        self._det = None
        self._fs_ch = 0.0
        self._carry = np.zeros(0, dtype=np.complex64)
        self._out_of_span = False
        self._stats: dict = {}
        self._d_credit = 0.0
        self._d_idle_t = 0.0
        self._d_t = 0.0
        # packets, captures
        self.packets: collections.deque = collections.deque(maxlen=MAX_PACKETS)
        self._spectra: collections.OrderedDict = collections.OrderedDict()
        self._cring: collections.deque = collections.deque()     # (abs start index, channel IQ), under _dsp_lock
        self._cring_n = 0
        self._cn = 0                                              # channel samples fed to the detector (its index base)
        self._iqs: collections.OrderedDict = collections.OrderedDict()   # packet id -> (abs start index, IQ slice)
        self._next_id = 1
        self._ring: collections.deque = collections.deque()
        self._ring_n = 0
        self._rec: dict | None = None
        self.captures: collections.OrderedDict = collections.OrderedDict()
        self._next_cap = 1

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
            self._analyzer.reset(hw["sample_rate"])
            self._reset_ring()
            self._rebuild()
            self._stop = threading.Event()
            self._running = True
            self._thread = threading.Thread(target=self._reader, args=(dev, self._stop), name="lora-reader", daemon=True)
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
            self.error = "The dongle is in use by another application"
        self._broadcast_state()

    def share_need(self, slot):
        return self.hw["center_hz"], self.hw["sample_rate"], None

    def status(self) -> dict:
        return {"running": self._running, "clients": len(self.clients), "error": self.error,
                "center_hz": self.hw["center_hz"], "sample_rate": self.hw["sample_rate"],
                "channel": dict(self.ch), "packets": len(self.packets),
                "channels": len(self.multi["channels"]) if self.multi else 1}

    def demo_install(self, device) -> None:
        from .synth import LoraDemo
        demo = LoraDemo()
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
        """(Re)create the channel filter and detector from hardware + channel settings."""
        with self._dsp_lock:
            fs, center, ch = self.hw["sample_rate"], self.hw["center_hz"], self.ch
            off = ch["freq_hz"] - center
            self._out_of_span = abs(off) + ch["bw"] / 2 > fs / 2 * 0.97
            self._carry = np.zeros(0, dtype=np.complex64)
            self._stats = {}
            self._cring.clear()
            self._cring_n = 0
            self._cn = 0
            if self.multi:
                sfs = list(range(7, 13)) if ch["sf"] == "auto" else [int(ch["sf"])]
                self._chf = gw = gateway.Gateway(fs, center, self.multi["channels"], sfs=sfs, direction=self.multi["direction"],
                                                 sync_word=ch["sync_word"], ldro=self.phy["ldro"])
                gw.follow = self.multi["follow"]
                self._det = None
                self._fs_ch = gw.fs_out
                self._out_of_span = not all(gw.usable)
                return
            if self._out_of_span:
                self._chf = self._det = None
                return
            self._chf = ChannelFilter(fs, off, ch["bw"], oversample=OVERSAMPLE)
            self._fs_ch = float(self._chf.fs_out)
            cands = list(range(7, 13)) if ch["sf"] == "auto" else [int(ch["sf"])]
            self._det = Detector(ch["bw"], self._fs_ch, sf_candidates=cands, sync_word=ch["sync_word"],
                                 freq_hz=float(ch["freq_hz"]))
            self._det.ldro = self.phy["ldro"]

    def _reset_ring(self) -> None:
        self._ring.clear()
        self._ring_n = 0

    def _sf_now(self) -> int | None:
        if self.ch["sf"] != "auto":
            return int(self.ch["sf"])
        st = self._stats
        return st.get("best_sf") if (st.get("sf_confidence") or 0) > 0.15 else None

    # ------------------------------------------------------------ reader thread
    def _reader(self, dev, stop: threading.Event) -> None:
        loop = self._loop
        try:
            while not stop.is_set():
                fs = int(self.hw["sample_rate"])
                iq = dev.read(max(NBINS, fs // CHUNK_PER_SEC))
                if stop.is_set():
                    break
                line = self._analyzer.process(iq)
                spec = None
                if line is not None:
                    spec = _SPEC_HDR.pack(ord("S"), float(self.hw["center_hz"]), float(fs), NBINS) + line.tobytes()
                self._ring.append((iq, fs, float(self.hw["center_hz"])))
                self._ring_n += len(iq)
                while self._ring_n - len(self._ring[0][0]) > RING_SECONDS * fs:
                    self._ring_n -= len(self._ring.popleft()[0])
                done = self._record(iq)
                with self._dsp_lock:
                    lines, dfr, events, stats = self._analyse(iq)
                    sf = self._sf_now()
                    packets = [self._store(e, sf) for e in events]
                loop.call_soon_threadsafe(self._deliver, spec, lines, dfr, packets, stats, done)
        except Exception as e:                       # device died, or closed under us
            if not stop.is_set():
                log.warning("lora reader stopped: %s", e, exc_info=True)
                loop.call_soon_threadsafe(self._on_reader_error, dev, str(e) or type(e).__name__)

    def _analyse(self, iq: np.ndarray):
        gw = self._chf if isinstance(self._chf, gateway.Gateway) else None      # not self.multi: that changes in another thread
        if self._chf is None or (self._det is None and gw is None):
            return [], [], [], {}
        if gw is not None:
            before = gw.end
            events = gw.process(iq)
            c = self._shown(gw)
            ch = gw.samples(c, gw.end - before)[1]
            if not self._cring:                                # just switched to this channel: with what is known of its past
                self._cn, ch = gw.samples(c, len(gw._x[0]) if gw.live else 0)
        else:
            ch = self._chf.process(iq)
        if len(ch):
            self._cring.append((self._cn, ch))
            self._cn += len(ch)
            self._cring_n += len(ch)
            while len(self._cring) > 1 and self._cring_n - len(self._cring[0][1]) >= CH_RING_SAMPLES:
                self._cring_n -= len(self._cring.popleft()[1])
        if gw is not None:
            stats = gw.stats(c)
        else:
            events = self._det.process(np.conj(ch) if self.phy["iq_inverted"] else ch) or []
            stats = self._det.stats()
        self._stats = stats
        sf = self._sf_now()
        fs_ch = self._fs_ch
        # 'C': short unaveraged FFT lines (chirps appear as diagonals)
        nb = 64 if (sf or 9) <= 8 else 128 if (sf or 9) <= 10 else 256
        lines = []
        nlines = max(1, int(round(C_LINES_PER_SEC / CHUNK_PER_SEC)))
        if len(ch) >= nb:
            win = np.hanning(nb).astype(np.float32)
            starts = np.linspace(0, len(ch) - nb, nlines).astype(int)
            seg = np.stack([ch[s:s + nb] for s in starts]) * win
            p = np.abs(np.fft.fftshift(np.fft.fft(seg, axis=1), axes=1)) ** 2 / float(win.sum()) ** 2
            u8 = np.clip((10 * np.log10(p + 1e-20) + 130.0) / 0.5, 0, 255).astype(np.uint8)
            hdr = _C_HDR.pack(ord("C"), fs_ch, nb)
            lines = [hdr + r.tobytes() for r in u8]
        # 'D': dechirped symbol windows
        dfr = self._dechirp_frames(ch, sf) if sf else []
        return lines, dfr, events, stats

    def _shown(self, gw) -> int:
        """Channel of ``gw`` for the channel views.  With ``follow`` it goes to where a frame begins, unless one is being shown."""
        f = self.ch["freq_hz"]
        c = min(range(len(gw.freqs)), key=lambda i: abs(gw.freqs[i] - f))
        if gw.follow and gw.locked and gw.receiving(c) is None:
            c = gw.locked[-1][0]
        if gw.freqs[c] != f:
            self.ch["freq_hz"] = gw.freqs[c]
            self._cring.clear()
            self._cring_n = 0
            self._carry = np.zeros(0, dtype=np.complex64)
        return c

    def _dechirp_frames(self, ch: np.ndarray, sf: int) -> list[bytes]:
        n = 1 << sf
        os_ = max(1, int(round(self._fs_ch / self.ch["bw"])))
        m = n * os_
        buf = np.concatenate((self._carry, ch)) if len(self._carry) else ch
        nwin = len(buf) // m
        self._carry = buf[nwin * m:].copy()
        if nwin == 0:
            return []
        now = time.monotonic()
        self._d_credit = min(D_MAX_PER_SEC, self._d_credit + (now - self._d_t or now) * D_MAX_PER_SEC)
        self._d_t = now
        keep = min(nwin, 64)
        idx = np.linspace(0, nwin - 1, keep).astype(int) if keep < nwin else np.arange(nwin)
        dn = downchirp(sf, self.ch["bw"], self._fs_ch)
        if len(dn) != m:
            return []
        w = buf[:nwin * m].reshape(nwin, m)[idx] * dn
        p = np.abs(np.fft.fft(w, axis=1)) ** 2
        p = p.reshape(len(idx), os_, n).sum(axis=1)
        db = 10 * np.log10(p + 1e-20)
        med = np.median(db, axis=1, keepdims=True)
        peak = db.max(axis=1) - med[:, 0]
        u8 = np.clip((db - med) / 40.0 * 255.0, 0, 255).astype(np.uint8)
        out = []
        hdr = _D_HDR.pack(ord("D"), sf, n)
        for k in range(len(idx)):
            if peak[k] >= D_PEAK_DB:
                if self._d_credit < 1:
                    continue
                self._d_credit -= 1
            elif now - self._d_idle_t < 1.0 / D_IDLE_PER_SEC:
                continue
            else:
                self._d_idle_t = now
            out.append(hdr + u8[k].tobytes())
        return out

    def _store(self, ev: dict, sf: int | None) -> dict:
        """Number a detector event, complete its decode and airtime, remember its spectra."""
        ev = dict(ev)
        kept, mat = ev.pop("_iq", None), ev.pop("_spectra", None)
        if mat is None:
            mat = getattr(self._det, "last_packet_spectra", None)
        pk = _clean(ev)
        pk["id"] = self._next_id
        if not pk.get("freq_hz"):
            pk["freq_hz"] = self.ch["freq_hz"]      # the detector works in the channel domain
        pk.setdefault("bw", self.ch["bw"])
        pk.setdefault("iq_inverted", self.phy["iq_inverted"])
        pk["fs_ch"] = self._fs_ch
        self._next_id += 1
        self._keep_iq(pk, kept)
        syms = pk.get("symbols") or []
        dec = pk.get("decoded")
        if dec is None and syms:
            try:
                dec = _clean(decode_packet(syms, pk["sf"], pk["bw"]))
            except Exception as e:                       # decoding is best effort
                log.debug("decode failed: %s", e)
                dec = None
            pk["decoded"] = dec
        imp = self.phy["implicit"]
        if imp and syms and 7 <= pk["sf"] <= 12:
            dec = _clean(decode_packet(syms, pk["sf"], pk["bw"], self.phy["ldro"], imp))
            pk["decoded"] = dec
        air = None
        if dec and dec.get("header_ok"):
            try:
                air = float(airtime_ms(pk["sf"], pk["bw"], int(dec["length"]), int(dec.get("cr", 1)),
                                       int(pk.get("preamble_syms") or 8), bool(dec.get("crc_present", True)), True))
            except Exception:
                air = None
        pk["airtime_ms"] = air if air is not None else pk.get("duration_ms")
        if mat is not None and syms and getattr(mat, "shape", (0, 0))[0] == len(syms):
            m = np.asarray(mat, dtype=np.float32)
            top = float(m.max())
            u8 = np.clip((m - (top - 40.0)) / 40.0 * 255.0, 0, 255).astype(np.uint8)
            self._spectra[pk["id"]] = (u8.shape[0], u8.shape[1], u8.tobytes())
            while len(self._spectra) > SPECTRA_KEPT:
                self._spectra.popitem(last=False)
        pk["debug"] = self._analyse_packet(pk, self._spectra_u8(pk["id"]), update=True)
        return pk

    # ------------------------------------------------------------ debug
    def _spectra_u8(self, pid: int):
        sp = self._spectra.get(pid)
        if not sp:
            return None
        return np.frombuffer(sp[2], np.uint8).reshape(sp[0], sp[1])

    def _analyse_packet(self, pk: dict, spec=None, *, update: bool = False, ignore_crc: bool = False,
                        with_stages: bool = False) -> dict:
        try:
            with self._dbg_lock:
                return _clean(dbg.analyse(pk, keys=self.keys, tracker=self.fcnt, mesh_channels=self.mesh_channels,
                                          mesh_view=self.mesh, spec_u8=spec, update=update, ignore_crc=ignore_crc,
                                          with_stages=with_stages))
        except Exception as e:                       # the debug layer must never break packet capture
            log.debug("debug analysis failed: %s", e)
            return {"error": str(e), "network": "unknown"}

    def _reanalyse_all(self) -> list:
        """Replay every stored packet through fresh FCnt tracker / mesh view (after the keys changed)."""
        with self._dbg_lock:
            self.fcnt = lorawan.FCntTracker()
            self.mesh = meshtastic.MeshView()
            items = []
            for pk in sorted(list(self.packets), key=lambda p: p["id"]):
                pk["debug"] = self._analyse_packet(pk, self._spectra_u8(pk["id"]), update=True)
                items.append({"id": pk["id"], "debug": pk["debug"]})
        return items

    def _set_keys(self, msg: dict) -> dict:
        ks = lorawan.KeyStore()
        for s in msg.get("lorawan") or []:
            da = str(s.get("devaddr", "")).strip().replace("0x", "")
            if not da:
                continue
            extra = {k: s[k] for k in ("f_nwk_s_int_key", "s_nwk_s_int_key", "nwk_s_enc_key") if s.get(k)}
            ks.set_session(int(da, 16), s.get("nwk_skey"), s.get("app_skey"), **extra)
        for a in msg.get("app_keys") or []:
            ks.add_app_key(a.get("key"), str(a.get("label", ""))[:40])
        chans = []
        for m in msg.get("mesh") or []:
            if str(m.get("name", "")).strip() or m.get("psk"):
                chans.append(meshtastic.Channel(str(m.get("name", "")), m.get("psk") or "AQ=="))
        with self._dbg_lock:
            self.keys, self.mesh_channels = ks, chans
        return {**ks.summary(), "mesh_channels": [c.name for c in chans]}

    def _packet_iq(self, pid: int):
        with self._dsp_lock:
            got = self._iqs.get(pid)
        return None if got is None else got[1]

    def _decode_with(self, msg: dict) -> dict:
        p = self._packet(int(msg["id"]))
        if p is None:
            raise ValueError("unknown packet id")
        sf, bw = int(msg.get("sf") or p["sf"]), p["bw"]
        inv = bool(msg.get("inverted", False))
        syms, pseudo = p.get("symbols") or [], dict(p)
        info = {}
        if sf != p["sf"] or inv:
            iq = self._packet_iq(p["id"])
            if iq is None:
                raise ValueError("the IQ of this packet is no longer retained (only the last %d packets)" % IQ_KEPT)
            ev = dbg.redetect(iq, p["fs_ch"], bw, sf, inverted=inv, ldro=msg.get("ldro"))
            if ev is None:
                return {"type": "debug_decode", "id": p["id"], "error": "no packet found with SF%d%s" % (sf, ", inverted IQ" if inv else "")}
            syms = ev["symbols"]
            pseudo.update(sf=sf, symbols=syms, sync_word=ev.get("sync_word"), snr_db=ev["snr_db"], preamble_syms=ev["preamble_syms"])
            info = {"redetected": True, "sync_word": ev.get("sync_word")}
        explicit = bool(msg.get("explicit", True))
        dec = dbg.decode_with(syms, sf, bw, explicit=explicit, length=msg.get("length"), cr=int(msg.get("cr") or 1),
                              crc=bool(msg.get("crc", True)), ldro=msg.get("ldro"))
        if dec is None:
            return {"type": "debug_decode", "id": p["id"], "error": "implicit header needs a payload length"}
        pseudo["decoded"] = _clean(dec)
        ana = self._analyse_packet(pseudo, None, update=False, ignore_crc=bool(msg.get("ignore_crc")), with_stages=True)
        return {"type": "debug_decode", "id": p["id"], "decoded": pseudo["decoded"], "debug": ana, **info}

    def _auto_try(self, msg: dict) -> dict:
        p = self._packet(int(msg["id"]))
        if p is None:
            raise ValueError("unknown packet id")
        res = dbg.auto_try_symbols(p.get("symbols") or [], p["sf"], p["bw"]) if p["sf"] in range(7, 13) else []
        if msg.get("iq"):
            iq = self._packet_iq(p["id"])
            if iq is None:
                raise ValueError("the IQ of this packet is no longer retained")
            res = dbg.auto_try_iq(iq, p["fs_ch"], p["bw"]) or res
        for r in res:
            pseudo = dict(p)
            pseudo["decoded"] = r["decoded"]
            r["decoded"] = _clean({k: r["decoded"].get(k) for k in ("ok", "header_ok", "header_checksum_ok", "length", "cr", "crc_present",
                                                        "crc_ok", "payload_hex", "payload_ascii", "corrected", "uncorrectable")})
        return {"type": "debug_autotry", "id": p["id"], "results": _clean(res)}

    def _presets(self) -> dict:
        regions = {}
        for r, (lo, hi, sp) in meshtastic.REGIONS.items():
            regions[r] = {"start_mhz": lo, "end_mhz": hi,
                          "default": {n: meshtastic.slot_frequency(r, n) for n in meshtastic.PRESETS}}
        plans = {k: {"name": v["name"], "default_up": v.get("default_up"), "channels": v.get("channels"), "rx2": v.get("rx2"),
                     "dr": {str(d): list(x) for d, x in v["dr"].items()}, "note": v["note"],
                     "up125": v.get("up125"), "up500": v.get("up500"), "down500": v.get("down500")}
                 for k, v in lorawan.PLANS.items()}
        return _clean({"groups": gateway.groups(), "meshtastic": {"presets": {n: {"sf": a, "bw": b, "cr": c, "note": meshtastic.PRESET_NOTES.get(n)}
                                                  for n, (a, b, c) in meshtastic.PRESETS.items()},
                                      "regions": regions, "sync_word": meshtastic.SYNC_WORD, "preamble": meshtastic.PREAMBLE},
                       "lorawan": {"plans": plans, "sync_word": 0x34}, "sync_words": dbg.SYNC_CHOICES})

    def _export_packet(self, p: dict) -> dict:
        d = {k: v for k, v in p.items()}
        d["payload_hex"] = (p.get("decoded") or {}).get("payload_hex")
        d["debug"] = self._analyse_packet(p, self._spectra_u8(p["id"]), update=False, with_stages=True)
        return _clean(d)

    def _ring_slice(self, i0: int, i1: int):
        """Channel IQ [i0, i1) from the rolling ring (clipped to what is still there): (start index, array) or None."""
        parts, first = [], None
        for st, a in self._cring:
            if st + len(a) <= i0 or st >= i1:
                continue
            a0, a1 = max(i0, st) - st, min(i1, st + len(a)) - st
            if first is None:
                first = st + a0
            parts.append(a[a0:a1])
        if not parts:
            return None
        return first, (np.concatenate(parts) if len(parts) > 1 else parts[0].copy())

    def _keep_iq(self, pk: dict, got=None) -> None:
        """Retain the channel IQ of a packet (one symbol of margin each side) for the chirp view. Under _dsp_lock."""
        st, en = pk.get("start_sample"), pk.get("end_sample")
        if st is None or en is None or not pk.get("fs_ch"):
            return
        ns = int(round((1 << int(pk["sf"])) * pk["fs_ch"] / pk["bw"]))
        if got is None:
            got = self._ring_slice(int(st) - ns, int(en) + ns)
        if got is None:
            return
        self._iqs[pk["id"]] = got
        while len(self._iqs) > 1 and (len(self._iqs) > IQ_KEPT
                                      or sum(len(v[1]) for v in self._iqs.values()) > IQ_KEPT_SAMPLES):
            self._iqs.popitem(last=False)

    def _chirps_build(self, pid, res: str = "med", dechirp: bool = False) -> dict:
        """Spectrogram payload of the chirp view for packet ``pid`` or (``pid`` None) the packet in progress."""
        if res not in CHIRP_RES:
            raise ValueError(f"res must be one of {CHIRP_RES}")
        pk = None
        if pid is None:
            with self._dsp_lock:
                sf, bw, fs = self._sf_now(), self.ch["bw"], self._fs_ch
                if sf is None or not fs or self._chf is None:
                    raise ValueError("no SF detected yet")
                ns = int(round((1 << sf) * fs / bw))
                got = self._ring_slice(self._cn - LIVE_SYMBOLS * ns, self._cn)
            if got is None:
                raise ValueError("no capture yet")
            i0, iq = got
        else:
            pk = self._packet(int(pid))
            if pk is None:
                raise KeyError("unknown packet id")
            with self._dsp_lock:
                kept = self._iqs.get(pk["id"])
            if kept is None:
                raise KeyError("channel IQ of this packet is no longer retained")
            i0, iq = kept
            sf, bw, fs = int(pk["sf"]), int(pk["bw"]), float(pk["fs_ch"])
            ns = int(round((1 << sf) * fs / bw))
        grid0 = (int(pk["start_sample"]) - i0) if pk else 0
        db, win, hop = chirp_stft(iq, sf, bw, fs, res=res, dechirp=dechirp, grid0=grid0)
        lo, hi = float(np.median(db)) + 4.0, float(db.max())
        u8 = np.clip((db - lo) / max(hi - lo, 1.0) * 255.0, 0, 255).astype(np.uint8)
        rows, cols = u8.shape
        out = {"id": pid if pid is not None else "live", "live": pid is None, "sf": sf, "bw": bw, "fs": fs,
               "res": res, "dechirp": bool(dechirp), "symbol_samples": ns, "win_samples": win, "hop_samples": hop,
               "n_samples": len(iq), "t0_samples": int(i0), "rows": rows, "cols": cols,
               "freq_lo_hz": 0.0 if dechirp else -bw / 2.0, "freq_hi_hz": float(bw) if dechirp else bw / 2.0,
               "db_lo": lo, "db_hi": hi, "u8_b64": base64.b64encode(u8.tobytes()).decode(),
               "freq_hz": self.ch["freq_hz"] if pk is None else pk.get("freq_hz"),
               "n_syms": 0, "preamble_syms": 0, "sync_syms": 0, "header_syms": 0, "payload_syms": 0, "symbols": [],
               "packet_start": None, "sync_start": None, "sfd_start": None, "payload_start": None, "end": None,
               "sync_word": None, "cfo_hz": None}
        if pk:
            syms = [int(v) for v in (pk.get("symbols") or [])]
            hdr = min(8, len(syms))
            out.update(n_syms=len(syms), preamble_syms=int(pk.get("preamble_syms") or 0), sync_syms=2,
                       header_syms=hdr, payload_syms=len(syms) - hdr, symbols=syms,
                       sync_word=pk.get("sync_word"), cfo_hz=pk.get("cfo_hz"),
                       packet_start=int(pk["start_sample"]) - i0, sfd_start=pk.get("sync_sample") - i0,
                       payload_start=pk.get("payload_sample") - i0, end=int(pk["end_sample"]) - i0)
            out["sync_start"] = out["packet_start"] + out["preamble_syms"] * ns
        return _clean(out)

    def _record(self, iq: np.ndarray):
        r = self._rec
        if r is None:
            return None
        need = r["samples"] - r["got"]
        part = iq[:need]
        data = np.empty(len(part) * 2, dtype=np.uint8)
        data[0::2] = np.clip(np.rint(part.real * 127.5 + 127.5), 0, 255).astype(np.uint8)
        data[1::2] = np.clip(np.rint(part.imag * 127.5 + 127.5), 0, 255).astype(np.uint8)
        r["chunks"].append(data.tobytes())
        r["got"] += len(part)
        if r["got"] >= r["samples"]:
            self._rec = None
            return r
        return None

    # ------------------------------------------------------------ event-loop side
    def _deliver(self, spec, lines, dfr, packets, stats, done) -> None:
        now = time.monotonic()
        live = set(self.clients)
        for pk in packets:
            self.packets.append(pk)
        msgs = [_dumps({"type": "packet", **pk}) for pk in packets]
        if any((pk.get("debug") or {}).get("network") == "meshtastic" for pk in packets):
            msgs.append(_dumps({"type": "mesh", **self.mesh.snapshot(time.time())}))
        if done is not None:
            self._finish_capture(done, msgs)
        for c in live:
            if spec is not None:
                c.spec = spec
            c.lines.extend(lines)
            c.dfr.extend(dfr)
            c.ctl.extend(msgs)
            if now - c.last_state >= STATE_PERIOD:
                c.last_state = now
                c.ctl.append(self._state_json())
            c.wake.set()

    def _finish_capture(self, r: dict, msgs: list) -> None:
        cid = self._next_cap
        self._next_cap += 1
        blob = b"".join(r["chunks"])
        self.captures[cid] = {"data": blob, "freq_hz": r["freq_hz"], "sample_rate": r["fs"]}
        while len(self.captures) > MAX_CAPTURES:
            self.captures.popitem(last=False)
        msgs.append(json.dumps({"type": "capture", "id": cid, "url": f"api/capture/{cid}.cu8", "bytes": len(blob),
                                "seconds": r["samples"] / r["fs"], "center_hz": r["freq_hz"], "sample_rate": r["fs"]}))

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
        st = self._stats or {}
        scores = {str(int(k)): round(float(v), 3) for k, v in (st.get("sf_scores") or {}).items()}
        return {"type": "state",
                "hardware": {"rates": rates.under(SAMPLE_RATES), "center_hz": hw["center_hz"], "sample_rate": hw["sample_rate"], "gain": hw["gain"],
                             "ppm": hw["ppm"], "kind": getattr(dev, "kind", None) or "none",
                             "name": getattr(dev, "name", None) or ""},
                "channel": {"freq_hz": ch["freq_hz"], "bw": ch["bw"], "sf": ch["sf"], "sync_word": ch["sync_word"],
                            "fixed_sf": ch["sf"] != "auto", "fs_ch": self._fs_ch, "out_of_span": self._out_of_span},
                "stats": {"noise_db": st.get("noise_db"), "activity": st.get("activity"), "best_sf": st.get("best_sf"),
                          "sf_confidence": st.get("sf_confidence"), "sf_scores": scores, "cfo_hz": st.get("cfo_hz")},
                "multi": {**self.multi, "channels": self._chf.channels()} if self.multi and isinstance(self._chf, gateway.Gateway) else None,
                "phy": dict(self.phy), "keys": self.keys.summary(),
                "mesh_channels": [c.name for c in self.mesh_channels],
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
            self._reset_ring()
            self._rebuild()

    async def _hardware(self, msg: dict) -> None:
        await asyncio.get_running_loop().run_in_executor(None, self._apply_hw, msg)
        self._broadcast_state()

    async def _set_multi(self, msg: dict) -> None:
        """Listen to all the channels of a plan (or of a list) at once, or go back to one."""
        old, ch = self.multi, dict(self.ch)
        plan, freqs = msg.get("plan"), msg.get("channels")
        if plan is None and freqs is None:
            self.multi = None
            self._rebuild()
            return self._broadcast_state()
        if freqs is None:
            g = next((g for g in gateway.groups() if g["id"] == plan), None)
            if g is None:
                raise ValueError(f"unknown channel plan {plan!r}")
            freqs = g["channels"]
        else:
            plan, freqs = None, sorted({float(f) for f in freqs})
            if not 1 <= len(freqs) <= gateway.MAX_CHANNELS or not all(MIN_FREQ <= f <= MAX_FREQ for f in freqs):
                raise ValueError(f"channels must be 1..{gateway.MAX_CHANNELS} frequencies in Hz")
        direction = msg.get("direction") or (old or {}).get("direction") or "up"
        if direction not in gateway.DIRECTIONS:
            raise ValueError(f"direction must be one of {', '.join(gateway.DIRECTIONS)}")
        center, rate = gateway.tuning(freqs, 125000, rates.under(SAMPLE_RATES))
        self.multi = {"plan": plan, "channels": [float(f) for f in freqs], "direction": direction, "follow": bool(msg.get("follow", True))}
        self.ch["bw"] = 125000
        if self.ch["freq_hz"] not in self.multi["channels"]:
            self.ch["freq_hz"] = self.multi["channels"][0]
        hw = self.hw
        lo, hi = min(freqs) - 62500, max(freqs) + 62500
        fits = max(hi - hw["center_hz"], hw["center_hz"] - lo) <= USABLE_SPAN * hw["sample_rate"]
        try:
            if not fits:
                await self._hardware({"center_hz": center, **({"sample_rate": rate} if rate != hw["sample_rate"] else {})})
            else:
                self._rebuild()
        except Exception:                            # e.g. a receiver shared with another application: go on as before
            self.multi, self.ch = old, ch
            self._rebuild()
            self._broadcast_state()
            raise
        self._broadcast_state()

    def _focus(self, msg: dict) -> None:
        if not self.multi:
            raise ValueError("only one channel is being received")
        if "freq_hz" in msg:
            f = float(msg["freq_hz"])
            with self._dsp_lock:
                self.ch["freq_hz"] = min(self.multi["channels"], key=lambda c: abs(c - f))
                self._cring.clear()
                self._cring_n = 0
                self._carry = np.zeros(0, dtype=np.complex64)
        self.multi["follow"] = bool(msg.get("follow", False))
        if isinstance(self._chf, gateway.Gateway):
            self._chf.follow = self.multi["follow"]
        self._broadcast_state()

    async def _channel(self, msg: dict) -> None:
        ch = self.ch
        f = float(msg["freq_hz"]) if msg.get("freq_hz") is not None else ch["freq_hz"]
        bw = int(msg["bw"]) if msg.get("bw") is not None else ch["bw"]
        if not MIN_FREQ <= f <= MAX_FREQ:
            raise ValueError("freq_hz out of range")
        if bw not in BANDWIDTHS:
            raise ValueError(f"bw must be one of {BANDWIDTHS}")
        old, many = dict(ch), self.multi
        self.multi = None                            # choosing a channel ends the reception of all of them
        ch["freq_hz"], ch["bw"] = f, bw
        fs, center = self.hw["sample_rate"], self.hw["center_hz"]
        reach = USABLE_SPAN * fs - bw / 2
        if abs(f - center) > reach:
            try:
                await self._hardware({"center_hz": f + max(0.0, min(0.25 * fs, reach))})      # 500 kHz do not fit a quarter away
            except TuningRefused:                    # shared receiver: go on with the channel we had
                ch.update(old)
                self.multi = many
                self._rebuild()
                self._broadcast_state()
                raise
        else:
            self._rebuild()
            self._broadcast_state()

    def _bw_probe(self, snap: list) -> list[dict]:
        """Run the detector for each BW over ~1.5 s of raw capture."""
        fs, center = snap[0][1], snap[0][2]
        iq = np.concatenate([s[0] for s in snap])
        res = []
        for bw in BANDWIDTHS:
            off = self.ch["freq_hz"] - center
            if abs(off) + bw / 2 > fs / 2 * 0.97 or fs < OVERSAMPLE * bw:
                res.append({"bw": bw, "best_sf": None, "confidence": 0.0, "score": 0.0})
                continue
            try:
                chf = ChannelFilter(fs, off, bw, oversample=OVERSAMPLE)
                det = Detector(bw, float(chf.fs_out), sf_candidates=list(range(7, 13)), sync_word=self.ch["sync_word"],
                            freq_hz=float(self.ch["freq_hz"]))
                step = fs // 10
                for i in range(0, len(iq), step):
                    det.process(chf.process(iq[i:i + step]))
                st = det.stats()
                sc = [float(v) for v in (st.get("sf_scores") or {}).values()]
                res.append({"bw": bw, "best_sf": st.get("best_sf"), "confidence": float(st.get("sf_confidence") or 0),
                            "score": max(sc) if sc else 0.0})
            except Exception as e:
                log.warning("bw probe %s failed: %s", bw, e)
                res.append({"bw": bw, "best_sf": None, "confidence": 0.0, "score": 0.0})
        return res

    # ------------------------------------------------------------ http / ws
    def subapp(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/", self._index)
        app.router.add_get("/ws", self._ws)
        app.router.add_get("/api/status", self._api_status)
        app.router.add_get("/api/packets", self._api_packets)
        app.router.add_get(r"/api/packets/{id:\d+}/symbols.json", self._api_symbols)
        app.router.add_get(r"/api/capture/{id:\d+}.cu8", self._api_capture)
        app.router.add_get(r"/api/packets/{id:\d+}/chirps", self._api_chirps)
        app.router.add_get("/api/chirps/live", self._api_chirps)
        app.router.add_get("/api/debug/presets", self._api_presets)
        app.router.add_get("/api/debug/export.json", self._api_export_all)
        app.router.add_get(r"/api/packets/{id:\d+}/export.json", self._api_export)
        app.router.add_get(r"/api/packets/{id:\d+}/payload.hex", self._api_hex)
        app.router.add_get(r"/api/packets/{id:\d+}/iq.cu8", self._api_iq)
        if STATIC_DIR.is_dir():
            app.router.add_static("/static/", STATIC_DIR, follow_symlinks=False)
        return app

    async def _index(self, request: web.Request):
        f = STATIC_DIR / "index.html"
        if not f.exists():
            return web.Response(status=503, text="UI files are missing (websdr/apps/lora/static/index.html)")
        return web.FileResponse(f, headers={"Cache-Control": "no-cache"})

    async def _api_status(self, request: web.Request):
        return web.json_response(_clean(self.status()))

    async def _api_packets(self, request: web.Request):
        pks = list(self.packets)
        if request.query.get("format") != "csv":
            return web.json_response(_clean(pks))
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["id", "time", "freq_hz", "bw", "sf", "snr_db", "rssi_dbfs", "cfo_hz", "airtime_ms", "length",
                    "crc_ok", "payload_hex", "symbols"])
        for p in pks:
            d = p.get("decoded") or {}
            w.writerow([p["id"], p.get("t"), p.get("freq_hz"), p.get("bw"), p.get("sf"), p.get("snr_db"),
                        p.get("rssi_dbfs"), p.get("cfo_hz"), p.get("airtime_ms"), d.get("length"), d.get("crc_ok"),
                        d.get("payload_hex"), " ".join(map(str, p.get("symbols") or []))])
        return web.Response(text=out.getvalue(), content_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="lora-packets.csv"'})

    def _packet(self, pid: int) -> dict | None:
        return next((p for p in self.packets if p["id"] == pid), None)

    async def _api_symbols(self, request: web.Request):
        p = self._packet(int(request.match_info["id"]))
        if p is None:
            raise web.HTTPNotFound()
        return web.json_response({"id": p["id"], "sf": p["sf"], "symbols": p.get("symbols") or []})

    async def _api_chirps(self, request: web.Request):
        pid = request.match_info.get("id")
        q = request.query
        try:
            body = await asyncio.get_running_loop().run_in_executor(
                None, self._chirps_build, None if pid is None else int(pid), q.get("res", "med"),
                q.get("dechirp", "0") in ("1", "true"))
        except KeyError as e:
            raise web.HTTPNotFound(text=str(e).strip("'\""))
        except ValueError as e:
            raise web.HTTPBadRequest(text=str(e))
        return web.json_response(body)

    async def _api_presets(self, request: web.Request):
        return web.json_response(self._presets())

    async def _api_export(self, request: web.Request):
        p = self._packet(int(request.match_info["id"]))
        if p is None:
            raise web.HTTPNotFound()
        pid = p["id"]
        return web.Response(text=json.dumps(self._export_packet(p), indent=1), content_type="application/json",
                            headers={"Content-Disposition": f'attachment; filename="lora-packet-{pid}.json"'})

    async def _api_export_all(self, request: web.Request):
        items = [self._export_packet(p) for p in list(self.packets)]
        return web.Response(text=json.dumps(items), content_type="application/json",
                            headers={"Content-Disposition": 'attachment; filename="lora-packets-debug.json"'})

    async def _api_hex(self, request: web.Request):
        p = self._packet(int(request.match_info["id"]))
        if p is None:
            raise web.HTTPNotFound()
        return web.Response(text=((p.get("decoded") or {}).get("payload_hex") or "") + "\n", content_type="text/plain")

    async def _api_iq(self, request: web.Request):
        p = self._packet(int(request.match_info["id"]))
        iq = None if p is None else self._packet_iq(p["id"])
        if iq is None:
            raise web.HTTPNotFound(text="IQ of this packet is not retained")
        name = f"lora_packet{p['id']}_{int(p['freq_hz'])}Hz_{int(p['fs_ch'])}sps_sf{p['sf']}_bw{int(p['bw'])}.cu8"
        return web.Response(body=dbg.to_cu8(iq), content_type="application/octet-stream",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def _api_capture(self, request: web.Request):
        cap = self.captures.get(int(request.match_info["id"]))
        if cap is None:
            raise web.HTTPNotFound()
        name = f"lora_{int(cap['freq_hz'])}Hz_{int(cap['sample_rate'])}sps.cu8"
        return web.Response(body=cap["data"], content_type="application/octet-stream",
                            headers={"Content-Disposition": f'attachment; filename="{name}"'})

    def _symbols_msg(self, p: dict) -> str:
        msg = {"type": "symbols", "id": p["id"], "sf": p["sf"], "symbols": p.get("symbols") or []}
        sp = self._spectra.get(p["id"])
        if sp:
            msg.update(n_syms=sp[0], nbins=sp[1], spectra_u8_b64=base64.b64encode(sp[2]).decode())
        return _dumps(msg)

    async def _sender(self, c: Client) -> None:
        ws = c.ws
        try:
            while True:
                await c.wake.wait()
                c.wake.clear()
                while c.ctl or c.spec is not None or c.lines or c.dfr:
                    if c.ctl:
                        await ws.send_str(c.ctl.popleft())
                    if c.spec is not None:
                        data, c.spec = c.spec, None
                        await ws.send_bytes(data)
                    if c.lines:
                        await ws.send_bytes(c.lines.popleft())
                    if c.dfr:
                        await ws.send_bytes(c.dfr.popleft())
        except (ConnectionResetError, RuntimeError, asyncio.CancelledError):
            pass

    async def _ws(self, request: web.Request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 16)
        await ws.prepare(request)
        self._loop = asyncio.get_running_loop()
        c = Client(ws)
        self.clients.add(c)
        self._snapshot = tuple(self.clients)
        self._cancel_idle()
        c.task = asyncio.ensure_future(self._sender(c))
        try:
            c.ctl.append(self._state_json())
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
            self._snapshot = tuple(self.clients)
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
        if kind == "get_packet":
            p = self._packet(int(msg["id"]))
            if p is None:
                raise ValueError("unknown packet id")
            c.ctl.append(_dumps({"type": "packet", **p}))
            c.ctl.append(self._symbols_msg(p))
            c.wake.set()
        elif kind == "get_chirps":
            pid = msg.get("id", "live")
            try:
                body = await asyncio.get_running_loop().run_in_executor(
                    None, self._chirps_build, None if pid == "live" else int(pid), msg.get("res", "med"),
                    bool(msg.get("dechirp", False)))
            except KeyError as e:
                raise ValueError(str(e).strip("'\""))
            c.ctl.append(_dumps({"type": "chirps", **body}))
            c.wake.set()
        elif kind == "debug_list":
            c.ctl.append(_dumps({"type": "debug_list", "packets": list(self.packets)[-200:]}))
            c.ctl.append(_dumps({"type": "mesh", **self.mesh.snapshot(time.time())}))
            c.wake.set()
        elif kind == "debug_get":
            p = self._packet(int(msg["id"]))
            if p is None:
                raise ValueError("unknown packet id")
            ana = self._analyse_packet(p, self._spectra_u8(p["id"]), ignore_crc=bool(msg.get("ignore_crc")), with_stages=True)
            c.ctl.append(_dumps({"type": "debug_detail", "id": p["id"], "debug": ana}))
            c.wake.set()
        elif kind == "debug_keys":
            summary = self._set_keys(msg)
            items = await asyncio.get_running_loop().run_in_executor(None, self._reanalyse_all)
            self._broadcast(_dumps({"type": "debug_update", "items": items, "keys": summary}))
            self._broadcast(_dumps({"type": "mesh", **self.mesh.snapshot(time.time())}))
            self._broadcast_state()
        elif kind == "debug_decode":
            res = await asyncio.get_running_loop().run_in_executor(None, self._decode_with, msg)
            c.ctl.append(_dumps(res))
            c.wake.set()
        elif kind == "debug_autotry":
            res = await asyncio.get_running_loop().run_in_executor(None, self._auto_try, msg)
            c.ctl.append(_dumps(res))
            c.wake.set()
        elif kind == "mesh_get":
            c.ctl.append(_dumps({"type": "mesh", **self.mesh.snapshot(time.time())}))
            c.wake.set()
        elif kind == "mesh_reset":
            self.mesh = meshtastic.MeshView()
            self._broadcast(_dumps({"type": "mesh", **self.mesh.snapshot(time.time())}))
        elif kind == "clear":
            self.fcnt = lorawan.FCntTracker()
            self.packets.clear()
            self._spectra.clear()
            with self._dsp_lock:
                self._iqs.clear()
            self._broadcast(json.dumps({"type": "cleared"}))
        elif not self._running:
            raise DeviceError(self.error or "receiver is not running")
        elif kind == "hardware":
            await self._hardware({k: msg[k] for k in ("center_hz", "sample_rate", "gain", "ppm") if k in msg})
        elif kind == "channel":
            await self._channel(msg)
        elif kind == "multi":
            await self._set_multi(msg)
        elif kind == "focus":
            self._focus(msg)
        elif kind == "sf":
            sf = msg.get("sf", "auto")
            if sf != "auto":
                sf = int(sf)
                if sf not in SF_RANGE:
                    raise ValueError("sf must be 'auto' or 5..12")
            self.ch["sf"] = sf
            self._rebuild()
            self._broadcast_state()
        elif kind == "sync":
            sw = msg.get("sync_word")
            if sw is not None:
                sw = int(sw)
                if not 0 <= sw <= 255:
                    raise ValueError("sync_word must be 0..255")
            self.ch["sync_word"] = sw
            self._rebuild()
            self._broadcast_state()
        elif kind == "phy_options":
            o = dict(self.phy)
            if "iq_inverted" in msg:
                o["iq_inverted"] = bool(msg["iq_inverted"])
            if "ldro" in msg:
                o["ldro"] = None if msg["ldro"] is None else bool(msg["ldro"])
            if "implicit" in msg:
                im = msg["implicit"]
                if im:
                    ln, cr = int(im["length"]), int(im["cr"])
                    if not (1 <= ln <= 255 and 1 <= cr <= 4):
                        raise ValueError("implicit header: length 1..255, cr 1..4")
                    im = {"length": ln, "cr": cr, "crc": bool(im.get("crc", True))}
                o["implicit"] = im or None
            self.phy = o
            self._rebuild()
            self._broadcast_state()
        elif kind == "record":
            sec = float(msg.get("seconds", 5))
            if not 0.5 <= sec <= MAX_RECORD_S:
                raise ValueError(f"seconds must be 0.5..{MAX_RECORD_S}")
            if self._rec is not None:
                raise ValueError("a recording is already in progress")
            fs = int(self.hw["sample_rate"])
            self._rec = {"samples": int(sec * fs), "got": 0, "chunks": [], "fs": fs, "freq_hz": float(self.hw["center_hz"])}
        elif kind == "probe_bw":
            snap = list(self._ring)
            if not snap:
                raise ValueError("no capture yet")
            res = await asyncio.get_running_loop().run_in_executor(None, self._bw_probe, snap)
            c.ctl.append(_dumps({"type": "probe", "results": res, "freq_hz": self.ch["freq_hz"]}))
            c.wake.set()
        else:
            raise ValueError(f"unknown message type {kind!r}")

    async def shutdown(self) -> None:
        for c in list(self.clients):
            await c.ws.close()
        await self.deactivate()
