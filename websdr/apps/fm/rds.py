"""RDS (EN 62106) decoder working on the WFM multiplex (MPX).

Chain (all stateful, block based, numpy only in the sample loops)::

    MPX -> mix 57 kHz down -> FIR decimate -> low-pass (~2.4 kHz)       complex baseband, ~19 kHz
        -> carrier frequency estimate (FFT of z^2, +-800 Hz, free-running subcarrier)
        -> bit clock PLL (1187.5 Hz line in |z|^2)
        -> half-bit sampling, y = x1 - x2 (biphase)
        -> Costas loop at the bit rate (python loop, 1187 iterations/s)
        -> differential decoding -> 26-bit block sync (CRC-10 syndromes, vectorised)
        -> group parsing (0A/0B PS+AF, 2A/2B RadioText, 4A clock) with confirmation of fields.

The subcarrier is never taken from the 19 kHz pilot, so stations with or without pilot work alike.

``RdsDecoder.info()`` returns a dict of everything decoded so far; ``version`` increments whenever one of the
published fields changes.
"""
from __future__ import annotations

import cmath
import datetime as _dt
import math
from collections import deque

import numpy as np
from scipy import signal

from ... import native
from ...dsp import NativeFir

SUBCARRIER_HZ = 57000.0
BIT_RATE = 1187.5
POLY = 0x5B9                       # x^10 + x^8 + x^7 + x^5 + x^4 + x^3 + 1
OFFSETS = {"A": 0x0FC, "B": 0x198, "C": 0x168, "C'": 0x350, "D": 0x1B4}
_SLOT_OF = {"A": 0, "B": 1, "C": 2, "C'": 2, "D": 3}
_SLOT_EXPECT = (("A",), ("B",), ("C", "C'"), ("D",))
_OFFSET_SYNDROMES = tuple(OFFSETS.values())

BAD_RUN_LIMIT = 8                  # consecutive bad blocks before block sync is dropped
HISTORY_BITS = 26 * 24
HALF_BIT_RETRY_S = 8.0           # unsynced this long -> try the other half-bit timing hypothesis

PTY_EU = ["None", "News", "Current Affairs", "Information", "Sport", "Education", "Drama", "Culture", "Science",
          "Varied", "Pop Music", "Rock Music", "Easy Listening Music", "Light Classical", "Serious Classical",
          "Other Music", "Weather", "Finance", "Children's Programmes", "Social Affairs", "Religion", "Phone In",
          "Travel", "Leisure", "Jazz Music", "Country Music", "National Music", "Oldies Music", "Folk Music",
          "Documentary", "Alarm Test", "Alarm"]
PTY_US = ["None", "News", "Information", "Sports", "Talk", "Rock", "Classic Rock", "Adult Hits", "Soft Rock", "Top 40",
          "Country", "Oldies", "Soft", "Nostalgia", "Jazz", "Classical", "Rhythm and Blues", "Soft Rhythm and Blues",
          "Foreign Language", "Religious Music", "Religious Talk", "Personality", "Public", "College", "Unassigned",
          "Unassigned", "Unassigned", "Unassigned", "Unassigned", "Weather", "Emergency Test", "Emergency"]


def _build_charset() -> list[str]:
    t = [" "] * 256
    for c in range(0x20, 0x7E):
        t[c] = chr(c)
    t[0x24], t[0x5E], t[0x60], t[0x7E] = "¤", "―", "‖", "¯"
    t[0x0D] = "\r"
    rows = ["áàéèíìóòúùÑÇŞß¡Ĳ", "âäêëîïôöûüñçşǧıĳ", "ªα©‰Ǧěňőπ€£$←↑→↓", "º¹²³±İńűµ¿÷°¼½¾§",
            "ÁÀÉÈÍÌÓÒÚÙŘČŠŽĐĿ", "ÂÄÊËÎÏÔÖÛÜřčšžđŀ", "ÃÅÆŒŷÝÕØÞŊŔĆŚŹŦð", "ãåæœŵýõøþŋŕćśźŧ "]
    for r, s in enumerate(rows):
        for i, ch in enumerate(s):
            t[0x80 + r * 16 + i] = ch
    return t


RDS_CHARSET = _build_charset()


def rds_char(code: int) -> str:
    return RDS_CHARSET[code & 0xFF]


# ------------------------------------------------------------------------------------------------ block level

def crc10(data16: int) -> int:
    """Check bits of a 16-bit data word (before the offset word is added)."""
    reg = (data16 & 0xFFFF) << 10
    for i in range(25, 9, -1):
        if reg >> i & 1:
            reg ^= POLY << (i - 10)
    return reg & 0x3FF


def syndrome(word26: int) -> int:
    reg = word26 & 0x3FFFFFF
    for i in range(25, 9, -1):
        if reg >> i & 1:
            reg ^= POLY << (i - 10)
    return reg & 0x3FF


def encode_block(data16: int, offset: str) -> int:
    """26-bit block: data (MSB first) followed by crc ^ offset word."""
    return ((data16 & 0xFFFF) << 10) | (crc10(data16) ^ OFFSETS[offset])


_COLS = [syndrome(1 << (25 - k)) for k in range(26)]        # syndrome of a single 1 at window position k (0 = oldest)


def _build_correction() -> dict[int, tuple[int, int]]:
    table: dict[int, tuple[int, int]] = {}
    bad: set[int] = set()
    for burst, nerr in ((1, 1), (3, 2)):
        for j in range(26 - nerr + 1):
            mask = burst << j
            s = syndrome(mask)
            if s in table or s in bad:
                bad.add(s)
                table.pop(s, None)
            else:
                table[s] = (mask, nerr)
    return table


_CORRECTION = _build_correction()


def _word(bits: np.ndarray) -> int:
    v = 0
    for b in bits.tolist():
        v = (v << 1) | b
    return v


# ------------------------------------------------------------------------------------------------ field helpers

class _Stable:
    """Value that is only committed after ``n`` identical consecutive observations (optionally the first one)."""
    __slots__ = ("n", "first", "value", "cand", "cnt")

    def __init__(self, n: int = 2, first: bool = False):
        self.n, self.first = n, first
        self.value = None
        self.cand = None
        self.cnt = 0

    def update(self, v):
        if self.value is None and self.first:
            self.value = v
            return
        if v == self.value:
            self.cand, self.cnt = None, 0
            return
        if v == self.cand:
            self.cnt += 1
        else:
            self.cand, self.cnt = v, 1
        if self.cnt >= self.n:
            self.value, self.cand, self.cnt = v, None, 0


def _decode_clock(b: int, c: int, d: int) -> str | None:
    mjd = ((b & 3) << 15) | (c >> 1)
    hour = ((c & 1) << 4) | (d >> 12)
    minute = (d >> 6) & 0x3F
    off = d & 0x1F
    if d & 0x20:
        off = -off
    if hour > 23 or minute > 59 or abs(off) > 24 or mjd < 40000:
        return None
    try:
        day = _dt.date(1858, 11, 17) + _dt.timedelta(days=mjd)
    except OverflowError:
        return None
    utc = _dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=_dt.timezone.utc)
    loc = utc.astimezone(_dt.timezone(_dt.timedelta(minutes=30 * off)))
    s = loc.strftime("%Y-%m-%dT%H:%M")
    mins = 30 * off
    sign = "+" if mins >= 0 else "-"
    return f"{s}{sign}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"


def _af_freq(code: int) -> float | None:
    return round(87.5 + 0.1 * code, 1) if 1 <= code <= 204 else None


# ------------------------------------------------------------------------------------------------ decoder

class RdsDecoder:
    """RDS decoder for one listener. Feed it float MPX (1.0 = 75 kHz deviation) at ``mpx_rate``."""

    FE_FFT = 8192            # zero-padded FFT length of the carrier frequency estimator
    FE_BLOCK = 4096          # samples (at the baseband rate) per estimate
    FE_RANGE = 1600.0        # search range of the squared signal (+-800 Hz of carrier offset)
    FE_MIN_CONF = 5.0

    def __init__(self, mpx_rate: float):
        self.mpx_rate = float(mpx_rate)
        if self.mpx_rate < 125000.0:
            raise ValueError("RDS needs an MPX sample rate of at least 125 kHz")
        self.decim = max(1, int(round(self.mpx_rate / 19000.0)))
        self.fs_b = self.mpx_rate / self.decim
        self.sps = self.fs_b / BIT_RATE
        h1 = _lowpass(self.mpx_rate, 2600.0, self.fs_b - 3000.0, 55.0)
        self._h1 = h1.astype(np.float32)[::-1].copy()
        self._fir1 = NativeFir(h1)
        self._h2 = _lowpass(self.fs_b, 2300.0, 3800.0, 55.0)
        # bins of the frequency estimator search band
        df = self.fs_b / self.FE_FFT
        kmax = int(self.FE_RANGE / df)
        self._fe_bins = np.concatenate((np.arange(self.FE_FFT - kmax, self.FE_FFT), np.arange(0, kmax + 1)))
        self._fe_freq = np.where(self._fe_bins >= self.FE_FFT // 2, self._fe_bins - self.FE_FFT, self._fe_bins) * df
        self._fe_win = signal.windows.hann(self.FE_BLOCK, sym=False).astype(np.float32)
        self._rot_cache: dict[int, np.ndarray] = {}
        self._w_mix = 2.0 * math.pi * SUBCARRIER_HZ / self.mpx_rate
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self) -> None:
        self._mix_ph = 0.0
        self._tail = np.zeros(0, dtype=np.complex64)
        self._zi2 = np.zeros(len(self._h2) - 1, dtype=np.complex64)
        self._fe = 0.0
        self._fe_valid = False
        self._fe_buf = np.zeros(0, dtype=np.complex64)
        self._fe_conf = 0.0
        self._nco_ph = 0.0
        self._v = np.zeros(0, dtype=np.complex64)
        self._v0 = 0                       # global index of _v[0]
        self._tb = 0.0                     # start of the next bit, global sample index (fractional)
        self._ts = self.sps
        self._psi = -math.pi / 2           # phase of the |z|^2 bit clock line at lock (bit start reference)
        self._clk_first = True
        self._th = 0.0                     # Costas phase / frequency (radians, radians per bit)
        self._fr = 0.0
        self._last_hard = 0
        self._samples = 0
        self._bit_count = 0
        self._unsync_bits = 0
        self._bits = np.zeros(0, dtype=np.uint8)
        self._syn = np.zeros(0, dtype=np.uint16)
        self._base = 0                     # absolute index of _bits[0]
        self._matches: deque = deque()     # (abs end, type) of every window whose syndrome is an offset word
        self._synced = False
        self._next_end = 0
        self._slot = 0
        self._bad_run = 0
        self._lost_end = -1
        self._last_good_end = -1
        self._blk: list = [None] * 4
        self._res: deque = deque(maxlen=64)
        self._last_good_bit = -10 ** 9
        self._groups = 0
        self._gps = 0.0
        self._gps_cnt = 0
        self._gps_t = 0.0
        self._counts: dict[str, int] = {}
        self._reset_fields()
        self._version = 0
        self._pub = self._snapshot()

    def _reset_fields(self) -> None:
        self._pi = _Stable(2)
        self._pty = _Stable(2)
        self._tp = _Stable(2)
        self._ta = _Stable(2)
        self._ms = _Stable(2)
        self._ps = [_Stable(2) for _ in range(4)]
        self._rt_slots = [_Stable(2, first=True) for _ in range(16)]
        self._rt_ab = None
        self._rt_ver = None
        self._rt_text: str | None = None
        self._rt_seg0 = 0
        self._clock: str | None = None
        self._af = _Stable(2)
        self._af_cur: list[float] = []
        self._af_left = 0

    # ------------------------------------------------------------------ public
    @property
    def locked(self) -> bool:
        return bool(self._synced and self._bit_count - self._last_good_bit < 2 * BIT_RATE)

    def info(self) -> dict:
        pi = self._pi.value
        pty = self._pty.value
        ps_parts = [s.value for s in self._ps]
        ps = "".join(ps_parts) if all(p is not None for p in ps_parts) else None
        ms = self._ms.value
        n = len(self._res)
        ber = (sum(self._res) / n) if n else 1.0
        return {"pi": None if pi is None else f"{pi:04X}",
                "pi_country": None if pi is None else pi >> 12,
                "pi_area": None if pi is None else (pi >> 8) & 0xF,
                "pi_ref": None if pi is None else pi & 0xFF,
                "ps": ps, "pty": pty,
                "pty_name": None if pty is None else PTY_EU[pty],
                "pty_name_us": None if pty is None else PTY_US[pty],
                "tp": bool(self._tp.value), "ta": bool(self._ta.value),
                "ms": None if ms is None else ("music" if ms else "speech"),
                "rt": self._rt_text, "clock": self._clock,
                "af": list(self._af.value or []),
                "locked": self.locked, "groups": self._groups, "gps": round(self._gps, 1),
                "ber": round(ber if self._synced or n else 1.0, 3),
                "carrier_offset_hz": round(self._fe, 1) if self._fe_valid else None,
                "version": self._version}

    def _snapshot(self) -> tuple:
        ps_parts = [s.value for s in self._ps]
        ps = "".join(ps_parts) if all(p is not None for p in ps_parts) else None
        return (self._pi.value, ps, self._pty.value, self._tp.value, self._ta.value, self._ms.value, self._rt_text,
                self._clock, tuple(self._af.value or ()), self.locked)

    def process(self, mpx: np.ndarray) -> None:
        x = np.asarray(mpx, dtype=np.float32)
        if x.size == 0:
            return
        self._samples += x.size
        u = self._front(x)
        if len(u):
            self._back(u)
        self._bump()

    def _bump(self) -> None:
        snap = self._snapshot()
        if snap != self._pub:
            self._pub = snap
            self._version += 1

    # ------------------------------------------------------------------ front end
    def _front(self, x: np.ndarray) -> np.ndarray:
        n = len(x)
        lib = native.get("dsp")
        if lib:
            x, xm = np.ascontiguousarray(x, dtype=np.float32), np.empty(n, dtype=np.complex64)
            lib.dsp_mix_real(x.ctypes.data, n, -self._mix_ph, -self._w_mix, xm.ctypes.data)
        else:
            rot = self._rot_cache.get(n)
            if rot is None:
                if len(self._rot_cache) > 16:
                    self._rot_cache.clear()
                rot = np.exp(-1j * self._w_mix * np.arange(n, dtype=np.float64)).astype(np.complex64)
                self._rot_cache[n] = rot
            xm = (x * rot) * np.complex64(cmath.exp(-1j * self._mix_ph))
        self._mix_ph = (self._mix_ph - self._w_mix * n) % (2.0 * math.pi)
        buf = np.concatenate((self._tail, xm)) if len(self._tail) else xm
        nt, dd = len(self._h1), self.decim
        nout = (len(buf) - nt) // dd + 1 if len(buf) >= nt else 0
        if nout <= 0:
            self._tail = buf
            return np.zeros(0, dtype=np.complex64)
        if lib:
            y = self._fir1.run(lib, buf, nt - 1, dd, nout)
        else:
            win = np.lib.stride_tricks.sliding_window_view(buf, nt)[: (nout - 1) * dd + 1: dd]
            y = (win @ self._h1).astype(np.complex64)
        self._tail = buf[nout * dd:]
        y, self._zi2 = signal.lfilter(self._h2, 1.0, y, zi=self._zi2)
        return y.astype(np.complex64, copy=False)

    # ------------------------------------------------------------------ carrier / clock / bits
    def _fe_update(self, u: np.ndarray) -> None:
        self._fe_buf = np.concatenate((self._fe_buf, u))
        while len(self._fe_buf) >= self.FE_BLOCK:
            seg = self._fe_buf[: self.FE_BLOCK]
            self._fe_buf = self._fe_buf[self.FE_BLOCK:]
            z2 = seg * seg * self._fe_win
            m = np.abs(np.fft.fft(z2, self.FE_FFT))[self._fe_bins]
            k = int(np.argmax(m))
            med = float(np.median(m)) + 1e-30
            conf = float(m[k]) / med
            self._fe_conf = conf
            if conf < self.FE_MIN_CONF or k == 0 or k == len(m) - 1:
                continue
            a, b, c = (math.log(m[k - 1] + 1e-30), math.log(m[k] + 1e-30), math.log(m[k + 1] + 1e-30))
            den = a - 2 * b + c
            frac = 0.5 * (a - c) / den if den < 0 else 0.0
            f2 = float(self._fe_freq[k]) + frac * (self.fs_b / self.FE_FFT)
            new = f2 / 2.0
            if not self._fe_valid:
                self._fe, self._fe_valid = new, True
            elif abs(new - self._fe) > 20.0:
                self._fe = new if conf > 2.0 * self.FE_MIN_CONF else self._fe
            else:
                self._fe += 0.5 * (new - self._fe)

    def _back(self, u: np.ndarray) -> None:
        n = len(u)
        self._fe_update(u)
        w = 2.0 * math.pi * self._fe / self.fs_b
        ph = self._nco_ph + w * np.arange(n, dtype=np.float64)
        self._nco_ph = (self._nco_ph + w * n) % (2.0 * math.pi)
        v = u * np.exp(-1j * ph).astype(np.complex64)
        self._v = np.concatenate((self._v, v)) if len(self._v) else v
        ts = self._ts
        vend = self._v0 + len(self._v) - 2                    # last index usable for interpolation
        nb = int(math.floor((vend - self._tb) / ts - 1.0)) + 1
        if nb <= 0:
            return
        m = np.arange(nb, dtype=np.float64)
        p1 = (self._tb + (m + 0.5) * ts) - self._v0
        p2 = (self._tb + (m + 1.0) * ts) - self._v0
        yv = self._interp(p1) - self._interp(p2)
        # bit clock error from the line at the bit rate in |z|^2
        n0 = int(math.ceil(self._tb))
        n1 = int(math.floor(self._tb + nb * ts))
        seg = self._v[n0 - self._v0: n1 - self._v0]
        if len(seg) > 8:
            pw = seg.real.astype(np.float64) ** 2 + seg.imag.astype(np.float64) ** 2
            ang = (2.0 * math.pi / ts) * (np.arange(n0, n0 + len(seg), dtype=np.float64) - self._tb)
            line = complex(np.dot(pw, np.exp(-1j * ang)))
            tot = float(pw.sum()) + 1e-30
            coh = abs(line) / tot
            if coh > 0.02:
                err = _wrap(cmath.phase(line) - self._psi)
                d = -err / (2.0 * math.pi) * ts
                kp = 1.0 if self._clk_first else 0.2
                self._clk_first = False
                self._tb += kp * d
                self._ts = min(max(self._ts + 0.002 * d, self.sps * 0.997), self.sps * 1.003)
        self._tb += nb * ts
        keep = int(math.floor(self._tb)) - 2
        if keep > self._v0:
            self._v = self._v[keep - self._v0:]
            self._v0 = keep
        self._costas(yv)

    def _interp(self, pos: np.ndarray) -> np.ndarray:
        i0 = np.floor(pos).astype(np.int64)
        fr = (pos - i0).astype(np.float32)
        v = self._v
        return v[i0] * (1.0 - fr) + v[i0 + 1] * fr

    def _costas(self, y: np.ndarray) -> None:
        th, fr = self._th, self._fr
        kp, ki = 0.07, 0.0025
        hard = np.empty(len(y), dtype=np.uint8)
        lib = native.get("dsp")
        if lib:
            st = np.array([th, fr])
            y = np.ascontiguousarray(y, dtype=np.complex64)
            lib.dsp_costas(y.ctypes.data, len(y), st.ctypes.data, hard.ctypes.data)
            th, fr = st.tolist()
        else:
            cos, sin, hyp = math.cos, math.sin, math.hypot
            for i, c in enumerate(y.tolist()):
                cc, ss = cos(th), sin(th)
                zr = c.real * cc + c.imag * ss
                zi = c.imag * cc - c.real * ss
                mag = hyp(zr, zi) + 1e-20
                if zr > 0:
                    e = zi / mag
                    hard[i] = 1
                else:
                    e = -zi / mag
                    hard[i] = 0
                fr += ki * e
                if fr > 0.3:
                    fr = 0.3
                elif fr < -0.3:
                    fr = -0.3
                th += fr + kp * e
        self._th, self._fr = th % (2.0 * math.pi), fr
        prev = np.concatenate((np.array([self._last_hard], dtype=np.uint8), hard))
        self._last_hard = int(hard[-1])
        self._bit_count += len(hard)
        self._feed_bits(prev[1:] ^ prev[:-1])
        self._tick(len(hard))

    def _tick(self, nbits: int) -> None:
        t = self._samples / self.mpx_rate
        if t - self._gps_t >= 1.0:
            dt = t - self._gps_t
            self._gps = 0.6 * self._gps + 0.4 * (self._gps_cnt / dt)
            self._gps_cnt, self._gps_t = 0, t
        # the bit clock line only tells the bit boundary up to its asymmetry: if nothing syncs for a while, try the other half
        if self._synced:
            self._unsync_bits = 0
        else:
            self._unsync_bits += nbits
            if self._unsync_bits > HALF_BIT_RETRY_S * BIT_RATE and self._fe_valid:
                self._psi = _wrap(self._psi + math.pi)
                self._unsync_bits = 0

    # ------------------------------------------------------------------ block / group sync
    def feed_bits(self, bits) -> None:
        """Feed already differentially decoded data bits (used by the tests and by the RF chain)."""
        self._feed_bits(np.asarray(bits, dtype=np.uint8))

    def _feed_bits(self, nb: np.ndarray) -> None:
        if len(nb) == 0:
            return
        old = len(self._bits)
        self._bits = np.concatenate((self._bits, nb)) if old else nb.astype(np.uint8)
        self._syn = np.concatenate((self._syn, np.full(len(nb), 0xFFFF, dtype=np.uint16)))
        total = len(self._bits)
        e0 = max(25, old)
        if e0 <= total - 1:
            nwin = total - e0
            seg = self._bits[e0 - 25:].astype(np.uint16)
            syn = np.zeros(nwin, dtype=np.uint16)
            for k in range(26):
                syn ^= seg[k: k + nwin] * np.uint16(_COLS[k])
            self._syn[e0:] = syn
            hit = np.flatnonzero(np.isin(syn, _OFFSET_SYNDROMES))
            for h in hit.tolist():
                s = int(syn[h])
                t = "A" if s == 0x0FC else "B" if s == 0x198 else "C" if s == 0x168 else "C'" if s == 0x350 else "D"
                self._matches.append((self._base + e0 + h, t))
        self._advance()
        self._bump()
        cut = len(self._bits) - HISTORY_BITS
        if cut > 0:
            self._bits = self._bits[cut:]
            self._syn = self._syn[cut:]
            self._base += cut
            lim = self._base + 25
            while self._matches and self._matches[0][0] < lim:
                self._matches.popleft()

    def _advance(self) -> None:
        last = self._base + len(self._bits) - 1
        guard = 0
        while guard < 10000:
            guard += 1
            if not self._synced:
                if not self._try_sync():
                    return
            if self._next_end > last:
                return
            self._block(self._next_end)
            self._next_end += 26

    def _try_sync(self) -> bool:
        ms = [m for m in self._matches if m[0] > self._lost_end]
        for j in range(len(ms)):
            pj, tj = ms[j]
            for i in range(j):
                pi_, ti = ms[i]
                d = pj - pi_
                if d % 26 or d // 26 > 6:
                    continue
                k = d // 26
                if (_SLOT_OF[tj] - _SLOT_OF[ti]) % 4 != k % 4:
                    continue
                self._synced = True
                self._next_end = pi_
                self._slot = _SLOT_OF[ti]
                self._bad_run = 0
                self._blk = [None] * 4
                return True
        return False

    def _block(self, end: int) -> None:
        loc = end - self._base
        s = int(self._syn[loc])
        slot = self._slot
        res = None
        for name in _SLOT_EXPECT[slot]:
            if s == OFFSETS[name]:
                res = (self._data(loc), 0)
                break
        if res is None:
            for name in _SLOT_EXPECT[slot]:
                fix = _CORRECTION.get(s ^ OFFSETS[name])
                if fix is not None:
                    word = _word(self._bits[loc - 25: loc + 1]) ^ fix[0]
                    res = (word >> 10, 1)
                    break
        self._res.append(0 if res is not None else 1)
        if res is None:
            self._bad_run += 1
            self._blk[slot] = None
        else:
            self._bad_run = 0
            self._last_good_end = end
            self._last_good_bit = self._bit_count
            self._blk[slot] = res
        if slot == 3:
            self._group(self._blk)
            self._blk = [None] * 4
        self._slot = (slot + 1) % 4
        if self._bad_run >= BAD_RUN_LIMIT:
            self._synced = False
            self._lost_end = self._last_good_end
            self._blk = [None] * 4

    def _data(self, loc: int) -> int:
        return _word(self._bits[loc - 25: loc - 9])

    # ------------------------------------------------------------------ groups
    def _group(self, blk: list) -> None:
        a, b, c, d = blk
        if a is not None and a[1] == 0:
            old = self._pi.value
            self._pi.update(a[0])
            if old is not None and self._pi.value != old:          # another station: forget everything else
                pi = self._pi
                self._reset_fields()
                self._pi = pi
        if b is None:
            return
        bd = b[0]
        gt, ver = bd >> 12, (bd >> 11) & 1
        key = f"{gt}{'B' if ver else 'A'}"
        self._counts[key] = self._counts.get(key, 0) + 1
        if all(x is not None for x in blk):
            self._groups += 1
            self._gps_cnt += 1
        self._tp.update(bool(bd >> 10 & 1))
        self._pty.update((bd >> 5) & 0x1F)
        if gt == 0:
            self._g0(bd, ver, c, d)
        elif gt == 2:
            self._g2(bd, ver, c, d)
        elif gt == 4 and not ver:
            if c is not None and d is not None:
                ck = _decode_clock(bd, c[0], d[0])
                if ck is not None:
                    self._clock = ck
        elif gt == 15 and ver:
            self._ta.update(bool(bd >> 4 & 1))

    def _g0(self, bd: int, ver: int, c, d) -> None:
        seg = bd & 3
        self._ta.update(bool(bd >> 4 & 1))
        self._ms.update(bool(bd >> 3 & 1))
        if d is not None:
            self._ps[seg].update(rds_char(d[0] >> 8) + rds_char(d[0] & 0xFF))
        if not ver and c is not None:
            self._af_codes(c[0] >> 8, c[0] & 0xFF)

    def _af_codes(self, c1: int, c2: int) -> None:
        for code in (c1, c2):
            if 225 <= code <= 249:
                self._af_cur = []
                self._af_left = code - 224
            elif self._af_left > 0:
                f = _af_freq(code)
                if f is None:
                    if code in (205, 224):
                        continue
                    self._af_left = 0
                    continue
                self._af_cur.append(f)
                self._af_left -= 1
                if self._af_left == 0:
                    self._af.update(tuple(self._af_cur))
                    self._af_cur = []

    def _g2(self, bd: int, ver: int, c, d) -> None:
        ab = (bd >> 4) & 1
        seg = bd & 0xF
        if self._rt_ver != ver or (self._rt_ab is not None and ab != self._rt_ab):
            self._rt_slots = [_Stable(2, first=True) for _ in range(16)]
            self._rt_text = None
            self._rt_seg0 = 0
        self._rt_ab, self._rt_ver = ab, ver
        if not ver:
            if c is None or d is None:
                return
            txt = "".join(rds_char(x) for x in (c[0] >> 8, c[0] & 0xFF, d[0] >> 8, d[0] & 0xFF))
        else:
            if d is None:
                return
            txt = rds_char(d[0] >> 8) + rds_char(d[0] & 0xFF)
        if seg == 0:
            self._rt_seg0 += 1
        self._rt_slots[seg].update(txt)
        self._rt_publish()

    def _rt_publish(self) -> None:
        parts: list[str] = []
        for s in self._rt_slots:
            if s.value is None:
                break
            parts.append(s.value)
        text = "".join(parts)
        cr = text.find("\r")
        if cr >= 0:
            msg = text[:cr]
        elif len(parts) == 16:
            msg = text
        elif len(parts) >= 2 and self._rt_seg0 >= 3:
            msg = text
        else:
            return
        msg = msg.rstrip(" \r")
        if msg != self._rt_text:
            self._rt_text = msg


def _wrap(a: float) -> float:
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _lowpass(fs: float, pass_hz: float, stop_hz: float, atten: float) -> np.ndarray:
    width = (stop_hz - pass_hz) / (fs / 2)
    n, beta = signal.kaiserord(atten, width)
    n = max(n, 9) | 1
    return signal.firwin(n, (pass_hz + stop_hz) / 2, window=("kaiser", beta), fs=fs)
