"""Meteor-M LRPT decoder: streaming IQ -> images.  See docs/lrpt.md for the signal format and the validation status.

    dec = LrptDecoder(fs=250_000)
    dec.feed(iq_chunk)              # complex64, any chunk size
    dec.images()                    # {apid: uint8 array (rows, 1568)}
    dec.status()                    # lock state, SNR, frames, RS counts, packets, lines
    dec.composite(66, 65, 64)       # RGB uint8
"""
from __future__ import annotations

import threading
import time
from typing import Dict, List, Optional

import numpy as np
from scipy import signal

from . import conv, rs
from .framing import FRAME_BYTES, VCDU_BYTES, PacketAssembler, derandomize, parse_vcdu
from .frontend import Frontend
from .image import ImageAssembler, TIME_APID, composite as _composite

FRAME_SOFT = FRAME_BYTES * 8 * 2  # 16384 soft values per frame
FRAME_SYMBOLS = FRAME_SOFT // 2
ASM_Z_MIN = 5.5  # correlation peak / std for a first detection
ASM_Z_CONFIRM = 3.5  # ... at the next frame position
SYNC_GOOD = 0.75  # normalised ASM correlation that counts as "sync present" (noise max in a +-16 window is ~0.5)
BATCH_FRAMES = 8
BAD_STREAK_UNLOCK = 6
CARRIER_LOCK_MIN = 0.13  # noise-only floor is ~0.09, a locked 2 dB signal gives ~0.18
VARIANTS = ("none", "symbol", "nrzm")


def _ssqrt(p: np.ndarray) -> np.ndarray:
    return np.sign(p) * np.sqrt(np.abs(p))


def orient(re: np.ndarray, im: np.ndarray, o: int):
    """One of the 8 signed permutations of the (I, Q) pair (the QPSK phase / I-Q swap ambiguity)."""
    swap = o >> 2
    sa = 1.0 - 2.0 * ((o >> 1) & 1)
    sb = 1.0 - 2.0 * (o & 1)
    a, b = (im, re) if swap else (re, im)
    return sa * a, sb * b


def diff_decode(re: np.ndarray, im: np.ndarray):
    """Soft differential decoding of each rail (meteor_decoder ``-diff``, the Meteor-M2-2 style)."""
    r = np.zeros_like(re)
    q = np.zeros_like(im)
    r[1:] = _ssqrt(re[1:] * re[:-1])
    q[1:] = _ssqrt(-im[1:] * im[:-1])
    return r, q


def flatten(re: np.ndarray, im: np.ndarray) -> np.ndarray:
    f = np.empty(2 * len(re), dtype=np.float32)
    f[0::2] = re
    f[1::2] = im
    return f


def _variants(diff) -> tuple:
    if diff is None or diff == "auto":
        return VARIANTS
    if diff is False or diff == "none":
        return ("none",)
    if diff is True or diff == "symbol":
        return ("symbol",)
    if diff == "nrzm":
        return ("nrzm",)
    raise ValueError("diff must be None, False/'none', True/'symbol' or 'nrzm'")


def _pattern(variant: str) -> np.ndarray:
    return conv.ASM_PATTERN_NRZM if variant == "nrzm" else conv.ASM_PATTERN


def _correlate(F: np.ndarray, variant: str) -> np.ndarray:
    c = signal.fftconvolve(F, _pattern(variant)[::-1], mode="valid")
    return np.abs(c) if variant == "nrzm" else c


class LrptDecoder:
    """Streaming Meteor-M LRPT decoder.

    fs: input sample rate in Hz (>= ~100 kHz).  symbol_rate: 72000 for Meteor-M2-x.
    modulation: 'qpsk' (Meteor-M2), 'oqpsk' (Meteor-M2-2/-3/-4 style) or 'auto' (try both until the frame sync is
    found).  diff: how the symbol stream is differentially coded: None = auto-detect, False/'none' = not,
    'nrzm' = NRZ-M on the information bits before the convolutional coder (what SatDump applies for M2-x 72k),
    True/'symbol' = differential per rail on the symbols (meteor_decoder ``-diff``).  rolloff: RRC roll-off of the
    receive filter (SatDump uses 0.5 for the 72k signals).  80 ksym/s interleaved transmissions are not supported.
    """

    def __init__(self, fs: float, symbol_rate: float = 72000.0, modulation: str = "auto", diff=None,
                 max_cfo: float = 8000.0, stride: Optional[int] = None, rolloff: float = 0.5):
        if modulation not in ("auto", "qpsk", "oqpsk"):
            raise ValueError("modulation must be 'auto', 'qpsk' or 'oqpsk'")
        self.fs = float(fs)
        self.symbol_rate = float(symbol_rate)
        self.modulation = modulation
        self._variants = _variants(diff)
        self._all_modes = ("qpsk", "oqpsk") if modulation == "auto" else (modulation,)
        self.fe = Frontend(fs, symbol_rate, modes=self._all_modes, max_cfo=max_cfo, rolloff=rolloff)
        self.pkt = PacketAssembler()
        self.img = ImageAssembler(stride=stride)
        self._symbol_input = False
        self._lock_obj = threading.RLock()  # feed() may run in a reader thread while the UI polls status()/images()
        self._reset_stats()
        self._to_search()
        self.cpu_time = 0.0
        self.input_samples = 0

    # ---- state ------------------------------------------------------------------------------------------------
    def _reset_stats(self):
        self.frames = 0
        self.frames_ok = 0
        self.frames_bad = 0
        self.rs_corrected = 0
        self.rs_failed = 0
        self.packets = 0
        self.vcdu_gaps = 0
        self.symbols = 0
        self.snr_db: Optional[float] = None
        self.evm_pct: Optional[float] = None
        self.onboard_ms: Optional[int] = None
        self.locks = 0
        self.slips = 0
        self.reorients = 0

    def _to_search(self):
        self.state = "searching" if (self.fe.acquired or self._symbol_input) else "acquiring"
        self._sre: Dict[str, List[np.ndarray]] = {m: [] for m in self._all_modes}
        self._sim: Dict[str, List[np.ndarray]] = {m: [] for m in self._all_modes}
        self._nsym = 0
        self._lock = None  # (mode, variant, orientation)
        self._pos = 0
        self._bad_streak = 0
        self._search_fail = 0
        self._last_search_n = 0
        self.fe.modes = list(self._all_modes)

    # ---- input ------------------------------------------------------------------------------------------------
    def feed(self, iq: np.ndarray) -> None:
        """Feed a chunk of complex IQ samples at ``fs`` (any size)."""
        with self._lock_obj:
            t0 = time.perf_counter()
            iq = np.asarray(iq)
            if iq.dtype != np.complex64:
                iq = iq.astype(np.complex64)
            self.input_samples += len(iq)
            out = self.fe.feed(iq)
            self._push(out)
            self.cpu_time += time.perf_counter() - t0

    def feed_symbols(self, re: np.ndarray, im: np.ndarray, mode: Optional[str] = None) -> None:
        """Feed soft symbols directly (e.g. a ``meteor_decoder`` soft file: ``re = s[0::2]``, ``im = s[1::2]``).
        Positive = bit 0 or 1 is irrelevant: all 8 polarity/swap combinations are tried."""
        mode = mode or self._all_modes[0]
        with self._lock_obj:
            self._symbol_input = True
            if self.state == "acquiring":
                self.state = "searching"
            t0 = time.perf_counter()
            self._push({mode: (np.asarray(re, dtype=np.float32), np.asarray(im, dtype=np.float32))})
            self.cpu_time += time.perf_counter() - t0

    def _push(self, out):
        if not self._symbol_input:
            if not self.fe.acquired and self.state != "locked":
                self.state = "acquiring"
            elif self.state == "acquiring":
                self.state = "searching"
        for m, (re, im) in out.items():
            if m in self._sre and len(re):
                self._sre[m].append(re)
                self._sim[m].append(im)
        n = len(next(iter(out.values()))[0]) if out else 0
        self._nsym += n
        self.symbols += n
        if n == 0:
            return
        if self.state != "locked":
            self._try_search()
        if self.state == "locked":
            self._process_locked()

    # ---- frame sync search ------------------------------------------------------------------------------------
    def _arrays(self, mode):
        if not self._sre[mode]:
            return np.zeros(0, np.float32), np.zeros(0, np.float32)
        re = np.concatenate(self._sre[mode]) if len(self._sre[mode]) != 1 else self._sre[mode][0]
        im = np.concatenate(self._sim[mode]) if len(self._sim[mode]) != 1 else self._sim[mode][0]
        self._sre[mode] = [re]
        self._sim[mode] = [im]
        return re, im

    def _try_search(self):
        need = 2 * FRAME_SYMBOLS + 600
        if self._nsym < need or self._nsym - self._last_search_n < FRAME_SYMBOLS // 2:
            return
        self._last_search_n = self._nsym
        best = None
        for m in self._all_modes:
            re, im = self._arrays(m)
            if len(re) < need:
                continue
            raw = {"none": (re, im)}
            if "symbol" in self._variants:
                raw["symbol"] = diff_decode(re, im)
            for var in self._variants:
                r, q = raw["none" if var == "nrzm" else var]
                for o in range(8):
                    F = flatten(*orient(r, q, o))
                    c = _correlate(F, var)
                    k = int(np.argmax(c))
                    sd = float(np.sqrt(np.mean(c * c))) + 1e-12  # rms: also right for the folded |c| of NRZ-M
                    z = float(c[k]) / sd
                    if z < ASM_Z_MIN:
                        continue
                    k2 = k + FRAME_SOFT
                    z2 = 0.0
                    if k2 + 16 < len(c):
                        z2 = float(np.max(c[max(k2 - 16, 0):k2 + 17])) / sd
                    elif k - FRAME_SOFT - 16 >= 0:
                        z2 = float(np.max(c[k - FRAME_SOFT - 16:k - FRAME_SOFT + 17])) / sd
                    if z2 < ASM_Z_CONFIRM:
                        continue
                    score = (z + z2) * (1.2 if var == "nrzm" else 1.0)  # NRZ-M also decodes (3 dB worse) as 'symbol'
                    if best is None or score > best[0]:
                        best = (score, m, var, o, k - conv.ASM_PATTERN_OFFSET)
        if best is None:
            self._search_fail += 1
            if self.fe.acquired and not self._symbol_input and self._search_fail >= 3 \
                    and self.fe.lock_metric < CARRIER_LOCK_MIN:
                self.fe.reset()
                self._to_search()
                return
            keep = 3 * FRAME_SYMBOLS  # keep the last ~3 frames only
            for m in self._all_modes:
                re, im = self._arrays(m)
                if len(re) > keep:
                    self._sre[m] = [re[-keep:]]
                    self._sim[m] = [im[-keep:]]
            self._nsym = min(self._nsym, keep)
            self._last_search_n = self._nsym
            return
        _, m, var, o, start = best
        start %= FRAME_SOFT  # also decode the frames that precede the detection (they are still buffered)
        self._lock = (m, var, o)
        self._pos = start
        self._bad_streak = 0
        self.state = "locked"
        self.locks += 1
        self.fe.modes = [m]
        for mm in self._all_modes:
            if mm != m:
                self._sre[mm] = []
                self._sim[mm] = []
        self._nsym = len(self._sre[m][0]) if self._sre[m] else 0

    # ---- locked processing ------------------------------------------------------------------------------------
    def _flat_for(self, mode, variant, o) -> np.ndarray:
        re, im = self._arrays(mode)
        if variant == "symbol":
            re, im = diff_decode(re, im)
        return flatten(*orient(re, im, o))

    def _locked_flat(self) -> np.ndarray:
        return self._flat_for(*self._lock)

    @staticmethod
    def _sync_window(flat: np.ndarray, expected: int, variant: str, win: int = 16):
        """Best normalised ASM correlation within +-win soft values of ``expected``: (start, score, score_at_expected)."""
        P = _pattern(variant)
        off = conv.ASM_PATTERN_OFFSET
        lo, hi = expected - win, expected + win
        if lo + off < 0 or hi + off + len(P) > len(flat):
            return expected, None, None
        seg = flat[lo + off:hi + off + len(P)]
        c = np.correlate(seg, P, mode="valid")
        if variant == "nrzm":
            c = np.abs(c)
        norm = len(P) * float(np.mean(np.abs(seg))) + 1e-9
        k = int(np.argmax(c))
        return lo + k, float(c[k]) / norm, float(c[win]) / norm

    def _refine(self, flat: np.ndarray, expected: int) -> int:
        start, score, at_exp = self._sync_window(flat, expected, self._lock[1])
        if score is not None and score > SYNC_GOOD and start != expected and score > 1.3 * at_exp:
            self.slips += 1
            return start
        return expected

    def _verify(self, mode, var, o, start) -> bool:
        flat = self._flat_for(mode, var, o)
        bits = conv.viterbi_frames(flat, [start], FRAME_BYTES * 8)[0]
        if var == "nrzm":
            bits = conv.nrzm_decode(bits)
        return self._rs_frame(np.packbits(bits))[0]

    def _sync_alive(self) -> bool:
        flat = self._locked_flat()
        _, sc, _ = self._sync_window(flat, self._pos, self._lock[1])
        return sc is None or sc >= SYNC_GOOD

    def _try_recover(self, start: int) -> Optional[int]:
        """A frame failed.  If the ASM is no longer where it should be, look for it (a) elsewhere with the current
        polarity (symbol slip / dropped samples) or (b) with another polarity/rotation (carrier phase slip); each
        candidate is verified by decoding the frame.  Returns the (possibly new) frame start or None."""
        mode, var, o = self._lock
        flat = self._locked_flat()
        _, cur, _ = self._sync_window(flat, start, var)
        if cur is None or cur >= SYNC_GOOD:
            return None
        q, sc, _ = self._sync_window(flat, start, var, win=700)
        if sc is not None and sc > SYNC_GOOD and q != start:
            self.slips += 1
            return q
        re, im = self._arrays(mode)
        raw = {"none": (re, im)}
        if "symbol" in self._variants:
            raw["symbol"] = diff_decode(re, im)
        best = None
        for v in (var,):  # the differential coding variant of a transmission does not change: only the rotation
            r, qq = raw["none" if v == "nrzm" else v]
            for oo in range(8):
                if (v, oo) == (var, o):
                    continue
                _, sc, _ = self._sync_window(flatten(*orient(r, qq, oo)), start, v)
                if sc is not None and sc > SYNC_GOOD and (best is None or sc > best[0]):
                    best = (sc, v, oo)
        if best is not None:
            self._lock = (mode, best[1], best[2])
            self.reorients += 1
            return start
        return None

    def flush(self) -> None:
        """Decode the frames still waiting in the buffer (end of a recording)."""
        with self._lock_obj:
            if self.state == "locked":
                self._process_locked(final=True)

    def _process_locked(self, final: bool = False):
        guard = 0 if final else 2 * 48 + 64
        while self.state == "locked":
            flat = self._locked_flat()
            var = self._lock[1]
            avail = len(flat)
            starts = []
            p = self._pos
            while len(starts) < BATCH_FRAMES and p + FRAME_SOFT + (guard + 40 if not final else -100) <= avail:
                p = self._refine(flat, p)
                starts.append(p)
                p += FRAME_SOFT
            if not starts:
                break
            bits = conv.viterbi_frames(flat, starts, FRAME_BYTES * 8)
            if var == "nrzm":
                bits = np.stack([conv.nrzm_decode(b) for b in bits])
            consumed = len(starts)
            new_pos = None
            for i, s in enumerate(starts):
                ok, fixed, res = self._rs_frame(np.packbits(bits[i]))
                if not ok:
                    new_pos = self._try_recover(s)
                    if new_pos is not None:
                        consumed = i  # redo from here with the new alignment / orientation
                        break
                self._account(ok, fixed, res, flat, s, bits[i], var)
            if new_pos is not None:
                self._pos = new_pos
                if consumed == 0:
                    continue
            else:
                self._pos = starts[-1] + FRAME_SOFT
            # drop consumed symbols (keep a margin for the Viterbi warm-up of the next frame)
            drop_sym = max(0, (self._pos - 400) // 2)
            m = self._lock[0]
            re, im = self._arrays(m)
            self._sre[m] = [re[drop_sym:]]
            self._sim[m] = [im[drop_sym:]]
            self._pos -= 2 * drop_sym
            self._nsym = len(re) - drop_sym
            if self._bad_streak >= BAD_STREAK_UNLOCK and self._sync_alive():
                self._bad_streak = BAD_STREAK_UNLOCK // 2  # frames are noisy but the ASM is still where it should be
            if self._bad_streak >= BAD_STREAK_UNLOCK or (self._bad_streak >= 2 and not self._symbol_input
                                                         and self.fe.lock_metric < CARRIER_LOCK_MIN):
                self._unlock()
                return
            if len(starts) < BATCH_FRAMES and consumed == len(starts):
                break

    def _unlock(self):
        if not self._symbol_input:
            self.fe.reset()  # the carrier loop may have wandered off during the dropout: re-run the coarse acquisition
        self.state = "searching" if self._symbol_input else "acquiring"
        self._lock = None
        self._bad_streak = 0
        self.fe.modes = list(self._all_modes)
        for m in self._all_modes:
            self._sre[m] = []
            self._sim[m] = []
        self._nsym = 0
        self._last_search_n = 0
        self._search_fail = 0

    @staticmethod
    def _rs_frame(raw: np.ndarray):
        frame = np.asarray(raw, dtype=np.uint8)
        fixed, res = rs.decode_frame(derandomize(frame[4:]))
        return all(r >= 0 for r in res), fixed, res

    def _account(self, ok, fixed, res, flat: np.ndarray, start: int, bits: np.ndarray, variant: str) -> bool:
        self.frames += 1
        self.rs_corrected += sum(r for r in res if r > 0)
        self.rs_failed += sum(1 for r in res if r < 0)
        if not ok:
            self.frames_bad += 1
            self._bad_streak += 1
            return False
        self._bad_streak = 0
        self.frames_ok += 1
        self._update_snr(flat, start, bits, variant)
        v = parse_vcdu(bytes(fixed[:VCDU_BYTES]))
        if v is None:
            return True
        for p in self.pkt.feed(v):
            self.packets += 1
            if p.apid == TIME_APID and len(p.data) >= 12:
                self._time_packet(p)
            else:
                self.img.add(p.apid, p.seq, p.data)
        self.vcdu_gaps = self.pkt.gaps
        return True

    def _time_packet(self, p):
        # meteor_decoder: hours, minutes, seconds, quarter-ms at bytes 8..11 of the data field after the header
        d = p.data
        h, m, s, q = d[8], d[9], d[10], d[11]
        if h < 24 and m < 60 and s < 60:
            self.onboard_ms = ((h * 60 + m) * 60 + s) * 1000 + q * 4

    def _update_snr(self, flat: np.ndarray, start: int, bits: np.ndarray, variant: str):
        seg = flat[start:start + FRAME_SOFT]
        if len(seg) < FRAME_SOFT or variant == "symbol":
            return
        info = conv.nrzm_encode(bits) if variant == "nrzm" else bits  # what the convolutional coder saw
        h = 1.0 - 2.0 * conv.encode(info).astype(np.float32)
        a = float(np.mean(seg * h))
        if a <= 0:
            return
        var = float(np.var(seg - a * h))
        snr = a * a / max(var, 1e-12)
        db = 10 * np.log10(snr)
        evm = 100.0 * np.sqrt(max(var, 0.0)) / a
        self.snr_db = db if self.snr_db is None else 0.8 * self.snr_db + 0.2 * db
        self.evm_pct = evm if self.evm_pct is None else 0.8 * self.evm_pct + 0.2 * evm

    # ---- outputs ----------------------------------------------------------------------------------------------
    def images(self) -> Dict[int, np.ndarray]:
        """{apid: uint8 array (rows, 1568)}: copies, growing 8 rows per decoded stripe."""
        with self._lock_obj:
            return self.img.images()

    def composite(self, r: int = 66, g: int = 65, b: int = 64, equalize: bool = True) -> np.ndarray:
        """RGB uint8 (rows, 1568, 3) from three channel APIDs (default 66/65/64 = channels 3,2,1); each channel is
        histogram-equalised unless ``equalize=False``.  Channels never received are black."""
        with self._lock_obj:
            return _composite(self.img.images(), r, g, b, equalize_channels=equalize)

    def status(self) -> dict:
        with self._lock_obj:
            return self._status()

    def _status(self) -> dict:
        locked = self.state == "locked"
        rt = None
        if self.input_samples and self.cpu_time > 0:
            rt = (self.input_samples / self.fs) / self.cpu_time
        return {
            "state": self.state,
            "locked": locked,
            "modulation": self._lock[0] if self._lock else None,
            "diff": self._lock[1] if self._lock else None,  # 'none' | 'symbol' | 'nrzm'
            "orientation": self._lock[2] if self._lock else None,
            "cfo_hz": float(self.fe.cfo_hz),
            "carrier_lock": float(self.fe.lock_metric),
            "snr_db": self.snr_db,
            "evm_pct": self.evm_pct,
            "symbols": self.symbols,
            "frames": self.frames,
            "frames_ok": self.frames_ok,
            "frames_bad": self.frames_bad,
            "rs_corrected": self.rs_corrected,
            "rs_failed": self.rs_failed,
            "packets": self.packets,
            "vcdu_gaps": self.vcdu_gaps,
            "mcus": self.img.mcus,
            "bad_packets": self.img.bad_packets,
            "lines": self.img.lines,
            "channels": self.img.apids(),
            "onboard_ms": self.onboard_ms,
            "locks": self.locks,
            "slips": self.slips,
            "reorients": self.reorients,
            "realtime_factor": rt,
        }


def load_iq(src, fs: Optional[float] = None):
    """Load IQ from an array, .npy, .wav (2 channel) or a raw file (complex64 'cf32' / uint8 / int16 pairs by extension).
    Returns (samples complex64, fs)."""
    if isinstance(src, np.ndarray):
        return src.astype(np.complex64), fs
    path = str(src)
    low = path.lower()
    if low.endswith(".npy"):
        return np.load(path).astype(np.complex64), fs
    if low.endswith(".wav"):
        from scipy.io import wavfile
        rate, data = wavfile.read(path)
        if data.ndim != 2 or data.shape[1] != 2:
            raise ValueError("WAV must be 2-channel (I/Q)")
        d = data.astype(np.float32)
        d /= 32768.0 if data.dtype == np.int16 else (128.0 if data.dtype == np.uint8 else 1.0)
        return (d[:, 0] + 1j * d[:, 1]).astype(np.complex64), float(fs or rate)
    if low.endswith((".s16", ".i16")):
        d = np.fromfile(path, dtype=np.int16).astype(np.float32) / 32768.0
    elif low.endswith((".u8", ".cu8")):
        d = (np.fromfile(path, dtype=np.uint8).astype(np.float32) - 127.5) / 127.5
    else:
        return np.fromfile(path, dtype=np.complex64), fs
    return (d[0::2] + 1j * d[1::2]).astype(np.complex64), fs


def decode_file(src, fs: Optional[float] = None, chunk: int = 1 << 16, **kw) -> LrptDecoder:
    """Decode a whole recording (array / .npy / .wav / raw cf32 / .s16 / .u8).  Returns the finished decoder."""
    x, rate = load_iq(src, fs)
    if rate is None:
        raise ValueError("sample rate required")
    dec = LrptDecoder(rate, **kw)
    for i in range(0, len(x), chunk):
        dec.feed(x[i:i + chunk])
    dec.flush()
    return dec
