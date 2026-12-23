"""DMR physical layer: IQ -> matched-filtered 4FSK at 20 samples per symbol -> synchronised bursts.

``Demod`` mixes the channel to zero, decimates it to 32 kHz, filters it (wide while searching, narrow and frequency-corrected once
a signal is tracked), demodulates FM and applies the receive half of the root-raised-cosine pair (roll-off 0.2), interpolated to
96 kHz.  ``Framer`` correlates with the sync patterns of TS 102 361-1 table 9.2 and follows up to two time slots, 60 ms per
burst, through the voice bursts that carry embedded signalling instead of a sync word.

The input is cut into fixed chunks inside, so the results do not depend on the sizes of the blocks that are fed.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy import signal

from ...dsp import FirDecimator
from . import coding as C

FS2 = 32000                       # after decimation
SPS = 20                          # samples per symbol after the matched filter (96 kHz)
FSY = FS2 * 3
BAUD = 4800
UNIT_HZ = 648.0                   # deviation of a +-1 symbol (+-3 -> 1944 Hz)
CHUNK = 32768
BURST = 288 * SPS                 # samples between bursts of one slot (60 ms)

SYNC = {                          # name -> (data word, voice word): each voice word is the data word with every symbol negated
    "BS": (0xDFF57D75DF5D, 0x755FD7DF75F7),
    "MS": (0xD5D7F77FD757, 0x7F7D5DD57DFD),
    "TS1": (0xF7FDD5DDFD55, 0x5D577F7757FF),
    "TS2": (0xD7557F5FF7F5, 0x7DFFD5F55D5F),
    "RC": (0xDD7FF5D757DD, 0x77D55F7DFD77),          # reserved word / stand-alone reverse channel of a mobile
}


def sync_symbols(word: int) -> np.ndarray:
    return C.DIBIT_SYM[C.from_int(word, 48).reshape(24, 2) @ [2, 1]].astype(np.float32)


KINDS = list(SYNC)
_TPL = np.array([sync_symbols(SYNC[k][0]) for k in KINDS]) / 3.0       # +-1, twelve of each


def rrc_taps(sps: float, span: int, beta: float = 0.2) -> np.ndarray:
    """Root raised cosine, unit gain at 0 Hz, ``2 * span * sps + 1`` taps."""
    n = int(round(span * sps))
    t = np.arange(-n, n + 1) / sps
    with np.errstate(divide="ignore", invalid="ignore"):
        h = (np.sin(np.pi * t * (1 - beta)) + 4 * beta * t * np.cos(np.pi * t * (1 + beta))) / (np.pi * t * (1 - (4 * beta * t) ** 2))
    h[n] = 1 - beta + 4 * beta / np.pi
    edge = np.abs(np.abs(4 * beta * t) - 1) < 1e-9
    h[edge] = beta / np.sqrt(2) * ((1 + 2 / np.pi) * np.sin(np.pi / (4 * beta)) + (1 - 2 / np.pi) * np.cos(np.pi / (4 * beta)))
    return h / h.sum()


class Demod:
    """``feed(iq)`` -> list of arrays of demodulated frequency (Hz) at 96 kHz, one per internal chunk."""

    TAPS2 = 65

    def __init__(self, fs: float, offset_hz: float) -> None:
        self.fs, self.off = int(fs), int(round(offset_hz))
        down = self.fs // FS2
        if down * FS2 != self.fs or CHUNK % down:
            raise ValueError(f"unsupported sample rate {fs}")
        n = int(7.4 * down) | 1
        self._dec = FirDecimator(signal.firwin(n, 13500, fs=self.fs, window=("kaiser", 5.0)), down)
        self._n1, self._down = n, down
        self._wide = signal.firwin(self.TAPS2, 7000, fs=FS2, window="hamming").astype(np.float32)
        self._narrow = signal.firwin(self.TAPS2, 4700, fs=FS2, window="hamming").astype(np.float32)
        self._rrc = (rrc_taps(SPS, 5) * 3).astype(np.float32)          # times 3: the interpolation inserts two zeros
        self._nco = np.exp(-2j * np.pi * (self.off * np.arange(1024) % self.fs) / self.fs).astype(np.complex64)
        self._row = 0                                                  # rows of 1024 samples mixed so far
        self._in: list[np.ndarray] = []
        self._have = 0
        self._h1 = np.zeros(n - 1, np.complex64)
        self._h2 = np.zeros(self.TAPS2 - 1, np.complex64)
        self._h3 = np.zeros(2 * 5 * SPS // 3 + 1, np.float32)
        self._last = np.complex64(1)
        self._ph = 0.0
        self.afc = 0.0                                                 # Hz, set by the framer
        self.locked = False
        self.power = 0.0                                               # channel power of the last chunk

    def feed(self, iq: np.ndarray):
        self._in.append(np.asarray(iq, np.complex64))
        self._have += len(iq)
        if self._have < CHUNK:
            return
        x = np.concatenate(self._in)
        k = 0
        while len(x) - k >= CHUNK:
            yield self._chunk(x[k:k + CHUNK])
            k += CHUNK
        self._in, self._have = [x[k:].copy()], len(x) - k

    def _chunk(self, x: np.ndarray) -> np.ndarray:
        rows = self._row + np.arange(CHUNK // 1024)
        self._row = (self._row + len(rows)) % self.fs                  # the phase repeats after fs rows
        ph = np.exp(-2j * np.pi * (self.off * 1024 % self.fs * rows % self.fs) / self.fs).astype(np.complex64)
        x = (x.reshape(-1, 1024) * self._nco * ph[:, None]).ravel()
        buf = np.concatenate((self._h1, x))
        self._h1 = buf[len(buf) - self._n1 + 1:]
        n2 = CHUNK // self._down
        z = self._dec.run(buf, self._n1 - 1, n2)
        afc = self.afc if self.locked else 0.0
        if afc:
            z = z * np.exp(-1j * (self._ph + 2 * np.pi * afc / FS2 * np.arange(1, n2 + 1))).astype(np.complex64)
            self._ph = (self._ph + 2 * np.pi * afc / FS2 * n2) % (2 * np.pi)
        buf = np.concatenate((self._h2, z))
        self._h2 = buf[n2:]
        z = np.convolve(buf, self._narrow if self.locked else self._wide, "valid").astype(np.complex64)
        self.power = float(np.vdot(z, z).real) / n2
        w = np.concatenate(([self._last], z))
        self._last = z[-1]
        f = np.angle(w[1:] * np.conj(w[:-1])) * np.float32(FS2 / (2 * np.pi)) + np.float32(afc)
        buf = np.concatenate((self._h3, np.clip(f, -7000, 7000).astype(np.float32)))
        self._h3 = buf[n2:]
        k = len(self._h3) * 3
        return signal.upfirdn(self._rrc, buf, 3)[k:k + 3 * n2]


def slice_symbols(u: np.ndarray) -> np.ndarray:
    return np.where(u >= 0, 1.0, -1.0) * np.where(np.abs(u) >= 2, 3.0, 1.0)


def symbols_to_bits(u: np.ndarray) -> np.ndarray:
    out = np.empty(2 * len(u), np.uint8)
    out[0::2] = u < 0
    out[1::2] = np.abs(u) >= 2
    return out


@dataclass
class Burst:
    """One received burst of 132 symbols."""

    t: float                      # seconds of signal (first symbol)
    slot: int                     # 1 or 2
    kind: str                     # BS, MS, TS1, TS2
    voice: int                    # -1 = data / control burst, 0..5 = voice burst A..F
    sym: np.ndarray               # 132 soft symbols, +-1 +-3
    bits: np.ndarray              # 264 bits
    sync: bool                    # carried a sync word
    cc: int = -1
    dt: int = -1                  # data type of the slot type field
    lcss: int = 0
    emb: bool = False             # embedded signalling field decoded
    sure: bool = False            # not noise: enough bursts of this slot have made sense (one with a valid CRC proves it by itself)
    errs: int = 0                 # bit errors seen in the fields decoded so far ...
    nbits: int = 0                # ... out of this many
    offset: float = 0.0
    dev: float = 0.0
    evm: float = 0.0              # rms symbol error, in symbol units
    cach: list = field(default_factory=list)       # [(time in 30 ms slots, AT, TC, LCSS, 17 bits)]

    @property
    def info(self) -> np.ndarray:
        return np.concatenate((self.bits[:98], self.bits[166:]))


class _Track:
    """One time slot being followed."""

    def __init__(self, kind: str, p: int, o: float, g: float, serial: int) -> None:
        self.kind, self.p, self.o, self.g, self.serial = kind, p, o, g, serial
        self.vc = -1              # position of the last voice burst in its superframe, -1 = not in voice
        self.miss = 0
        self.good = 0             # bursts in a row that made sense, until SURE
        self.votes = 0            # CACH: > 0 slot 2, < 0 slot 1
        self.slot = 0
        self.cc = -1


class Framer:
    THR = 0.87                    # normalised correlation for a sync word anywhere
    THR_KNOWN = 0.62              # the same where one is expected
    MAX_MISS = 8
    SURE = 3

    def __init__(self, demod: Demod) -> None:
        self.dem = demod
        self.y = np.zeros(BURST, np.float32)
        self.base = -BURST        # absolute index of y[0]
        self.scan = 0             # next sync position to look at
        self.tracks: list[_Track] = []
        self.pol = 1
        self._pv = 0              # evidence for the current polarity
        self._serial = 0
        self.rc_syncs = 0
        self.lost: list[int] = []  # slots whose signal has just gone

    # ---- helpers on absolute positions
    def _at(self, p: int, n: int) -> np.ndarray:
        i = p - self.base
        return self.y[i:i + n * SPS:SPS]

    def _rho(self, a: int, b: int) -> np.ndarray:
        """Normalised correlation of the sync words that would start at a..b-1 (templates x positions)."""
        i, n = a - self.base, b - a
        w = np.lib.stride_tricks.sliding_window_view(self.y[i:i + 23 * SPS + n], n)[::SPS]
        e = np.einsum("ij,ij->j", w, w) - w.sum(axis=0) ** 2 / 24
        return _TPL @ w / np.sqrt(24 * np.maximum(e, 1.0))

    def feed(self, iq: np.ndarray) -> list[Burst]:
        out: list[Burst] = []
        for y in self.dem.feed(iq):
            self.y = np.concatenate((self.y, y))
            cut = max(0, min(len(self.y) - 2 * BURST, self.scan - self.base - BURST // 2))
            self.y, self.base = self.y[cut:], self.base + cut
            self._run(out)
            tr = [t for t in self.tracks if t.miss < 3]
            self.dem.locked = bool(tr)
            if tr:
                self.dem.afc = float(np.clip(np.mean([t.o for t in tr]), -3000, 3000))
        return out

    @property
    def time(self) -> float:
        """Signal time up to which everything has been looked at."""
        return self.scan / FSY

    def _run(self, out: list[Burst]) -> None:
        end = self.base + len(self.y) - (24 + 54 + 12) * SPS - 24       # the burst and the next CACH are complete before here
        if end <= self.scan:
            return
        rho = self._rho(self.scan - 10, end + 10)
        best = np.abs(rho).max(axis=0)
        for i in np.flatnonzero(best[10:-10] > self.THR):
            if best[i:i + 21].argmax() != 10:
                continue
            p = self.scan + int(i)
            self._expected(p - 60, out)
            k = int(np.abs(rho[:, i + 10]).argmax())
            self._found(p, KINDS[k], 1 if rho[k, i + 10] > 0 else -1, out)
        self.scan = end
        self._expected(end - 60, out)

    def _expected(self, limit: int, out: list[Burst]) -> None:
        """Handle the bursts that the tracks expect to have their centre before ``limit``."""
        while True:
            due = [t for t in self.tracks if t.p + BURST <= limit]
            if not due:
                return
            t = min(due, key=lambda t: t.p)
            t.p += BURST
            r = self._rho(t.p - 16, t.p + 17)
            k, j = np.unravel_index(np.abs(r).argmax(), r.shape)
            sync = KINDS[k] == t.kind and abs(r[k, j]) > self.THR_KNOWN
            self._burst(t, (1 if r[k, j] > 0 else -1) if sync else 0, t.p - 16 + int(j) if sync else t.p, out)
            if t.miss >= self.MAX_MISS:
                self.tracks.remove(t)
                self.lost.append(t.slot)

    def _found(self, p: int, kind: str, sign: int, out: list[Burst]) -> None:
        for t in list(self.tracks):
            d = (p - t.p + BURST // 2) % BURST - BURST // 2
            if abs(d) <= 60 and kind == t.kind:
                if p - t.p > BURST // 2:
                    t.p = p
                    self._burst(t, sign, p, out)
                return
            if abs(d) < 125 * SPS:                                     # overlaps a slot that is being followed
                if t.miss < 2:
                    return
                self.tracks.remove(t)
                self.lost.append(t.slot)
        v = self._at(p, 24)
        s = _TPL[KINDS.index(kind)] * 3 * sign
        o, g = float(v.mean()), float(s @ v) / 216
        if not 0.55 * UNIT_HZ < g < 1.6 * UNIT_HZ or abs(o) > 2800:
            return
        if kind == "RC":
            self.rc_syncs += 1
            return
        self._serial += 1
        t = _Track(kind, p, o, g, self._serial)
        if len(self.tracks) >= 2:
            old = max(self.tracks, key=lambda t: t.miss)
            self.tracks.remove(old)
            self.lost.append(old.slot)
        self.tracks.append(t)
        self._burst(t, sign, p, out)

    # ---- one burst
    def _burst(self, t: _Track, sign: int, p: int, out: list[Burst]) -> None:
        o, g = t.o, t.g
        if sign:                                                       # the sync word gives offset and deviation
            v = self._at(p, 24)
            k = KINDS.index(t.kind)
            o1, g1 = float(v.mean()), float(_TPL[k] * sign @ v) / 72
            if 0.5 * UNIT_HZ < g1 < 1.7 * UNIT_HZ and abs(o1 - o) < 900:
                o, g = (o + o1) / 2, (g + g1) / 2
        i0 = p - 54 * SPS - self.base
        grid = i0 + np.arange(-5, 6)[:, None] + SPS * np.arange(132)
        u = (self.y[grid] - o) / g
        err = ((u - slice_symbols(u)) ** 2).mean(axis=1)
        d = int(err.argmin()) - 5
        if not sign:
            d = max(-1, min(1, d))
        v, dec = self.y[grid[d + 5]], slice_symbols(u[d + 5])
        c = dec - dec.mean()
        g2 = float(c @ v) / max(float(c @ c), 1.0)                      # 0 when the carrier has just gone
        if 0.5 * UNIT_HZ < g2 < 1.7 * UNIT_HZ:
            o, g = float(v.mean() - g2 * dec.mean()), g2
        u = (v - o) / g
        evm = float(np.sqrt(((u - slice_symbols(u)) ** 2).mean()))
        b = Burst((p - 54 * SPS) / FSY, 0, t.kind, -1, u * self.pol, symbols_to_bits(u * self.pol), bool(sign), offset=o, dev=g * 3, evm=evm)
        good = self._classify(t, sign, b)
        if t.good < self.SURE:                                         # noise folds to 0.58, a signal with 5 % of wrong bits to 0.5
            t.good = t.good + 1 if good and evm < 0.54 else 0
        b.sure = t.good >= self.SURE
        if good:
            t.miss = 0
            t.p = p + d
            t.o += 0.5 * (o - t.o)
            t.g += 0.5 * (g - t.g)
        else:
            t.miss += 1
        if t.kind == "BS":
            self._cach(t, p + d, o, g, b, good)
        elif t.kind != "MS":
            t.slot = 1 if t.kind == "TS1" else 2
        elif not t.slot:
            t.slot = 2 if any(x is not t and x.slot == 1 for x in self.tracks) else 1
        b.slot = t.slot
        if t.slot and (good or b.voice >= 0):
            b.cc = t.cc if b.cc < 0 else b.cc
            out.append(b)

    def _polarity(self, ev: int) -> None:
        self._pv = min(8, self._pv + ev)
        if self._pv <= -4:
            self.pol, self._pv = -self.pol, 0
            for t in self.tracks:
                t.vc = -1

    def _classify(self, t: _Track, sign: int, b: Burst) -> bool:
        x = b.bits
        flip = symbols_to_bits(-b.sym)
        st, se = C.GOLAY_20_8.decode(np.concatenate((x[98:108], x[156:166])))
        if sign:
            is_voice = sign * self.pol < 0
            if is_voice:
                _, alt = C.GOLAY_20_8.decode(np.concatenate((flip[98:108], flip[156:166])))
                if 0 <= alt <= 1:                                      # a data burst if the spectrum were inverted
                    self._polarity(-2)
                    return False
                b.voice = t.vc = 0
                return True
            self._polarity(1 if 0 <= se <= 1 else -1)
            t.vc = -1
            if se < 0:
                return False
            self._data(t, b, st, se)
            return True
        w, ee = C.QR_16_7.decode(np.concatenate((x[108:116], x[148:156])))
        cc = C.to_int(w[:4])
        if t.vc >= 0:
            t.vc = (t.vc + 1) % 6
            b.voice = t.vc
            if t.vc and 0 <= ee and (cc == t.cc or t.cc < 0 and ee <= 1):
                self._polarity(1)
                t.cc = b.cc = cc
                b.lcss, b.emb = C.to_int(w[5:7]), True
                b.errs, b.nbits = b.errs + int(ee), b.nbits + 16
                return True
            if 0 <= se <= 1 and C.to_int(st[:4]) == t.cc:              # the call ended and its terminator lost the sync word
                t.vc = b.voice = -1
                self._data(t, b, st, se)
                return True
            if t.miss >= 5:
                t.vc = b.voice = -1
            return False
        if 0 <= se <= 1 and C.to_int(st[:4]) == t.cc:
            self._data(t, b, st, se)
            return True
        if 0 <= C.QR_16_7.decode(np.concatenate((flip[108:116], flip[148:156])))[1] <= 1:
            self._polarity(-1)
        return False

    def _data(self, t: _Track, b: Burst, st, se) -> None:
        b.cc, b.dt = C.to_int(st[:4]), C.to_int(st[4:8])
        b.errs, b.nbits = b.errs + int(se), b.nbits + 20
        if se <= 1 or t.cc < 0:
            t.cc = b.cc

    def _cach(self, t: _Track, p: int, o: float, g: float, b: Burst, good: bool) -> None:
        """The CACH before the burst names its slot, the one after it the other slot."""
        for j, q in enumerate((p - 66 * SPS, p + 78 * SPS)):
            x = symbols_to_bits((self._at(q, 12) - o) / g * self.pol)
            at, tc, lcss, pay, e = C.cach_decode(x)
            if good:
                t.votes = max(-9, min(9, t.votes + (1 if tc ^ j else -1) * (1 if e else 2)))
            b.cach.append((q / (BURST / 2), at, tc, lcss, pay))
        v = t.votes - sum(x.votes for x in self.tracks if x is not t and x.kind == "BS")
        if v:
            t.slot = 2 if v > 0 else 1
