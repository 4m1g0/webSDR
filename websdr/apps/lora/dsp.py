"""LoRa DSP: chirp helpers, channel filter and a streaming chirp / packet detector with SF and CFO estimation.

Design notes (core decisions, see docs/lora-rds-spec.md section 2)
-----------------------------------------------------------------
* Channel rate ``fs_ch = oversample * bw`` with ``oversample`` an integer (default 2, ``ChannelFilter`` resamples
  rationally so any RTL-SDR rate works). The detector accepts 1, 2, 4 ... and internally works at the critical rate
  (``bw``): dechirp x decimate-by-oversample x FFT(N). Timing is therefore resolved to 1/oversample bin.
* Scan: for every candidate SF the stream is cut into consecutive windows of one symbol (hop = N samples, no overlap),
  each window is dechirped with a down-chirp and FFT'd (2x zero padded). A periodic preamble gives the same peak bin
  in every window whatever the alignment, so "4 of the last 5 windows have peak/mean above threshold at the same
  bin" locks the SF. Thresholds come from the noise-only distribution of peak/mean (false hit rate ~8 % per window).
* Lock: windows stay on the same grid; the first window that dechirps (with an up-chirp) to a strong peak is inside
  the 2.25 sync down-chirps. b_up = cfo + s and b_dn = cfo - s (bins) give the CFO and the window offset ``s`` to the
  symbol boundary (resolved modulo N/2 assuming |cfo| < BW/4). The boundary is then verified (sync word / first
  down-chirp) and payload windows start at SFD + 2.25 symbols; each symbol window is de-rotated by the tracked
  CFO + timing residual (PI loop), so the peak lands on an integer bin = raw symbol value.
* One packet at a time (no orthogonal-SF collision handling). Chunk boundaries never change the result: all window
  positions are a function of the stream index only.
"""
from __future__ import annotations

import collections
import math
import time
from fractions import Fraction
from functools import lru_cache

import numpy as np
from scipy import fft as sfft
from scipy import signal

from ... import native
from ...dsp import NativeFir
from . import phy

SF_RANGE = range(5, 13)


# ================================================================================================ chirps
def _n_samples(sf, bw, fs) -> int:
    return int(round((1 << int(sf)) * float(fs) / float(bw)))


def upchirp(sf, bw, fs, *, cfo=0.0, phase=0.0) -> np.ndarray:
    """One base up-chirp (symbol 0): -BW/2 -> +BW/2 in N = 2**sf / bw seconds, ``N*fs/bw`` complex64 samples."""
    n = _n_samples(sf, bw, fs)
    N = 1 << int(sf)
    t = np.arange(n) / float(fs)
    Ts = N / float(bw)
    ph = bw / (2.0 * Ts) * t * t - bw / 2.0 * t + cfo * t + phase / (2 * np.pi)
    return np.exp(2j * np.pi * ph).astype(np.complex64)


def downchirp(sf, bw, fs) -> np.ndarray:
    return np.conj(upchirp(sf, bw, fs))


@lru_cache(maxsize=32)
def _crit_chirp(sf: int) -> np.ndarray:
    """Critically sampled base up-chirp (N samples at fs = bw)."""
    N = 1 << sf
    n = np.arange(N, dtype=np.float64)
    return np.exp(2j * np.pi * (n * n / (2.0 * N) - n / 2.0)).astype(np.complex64)


def symbol_time(sf, bw) -> float:
    return (1 << int(sf)) / float(bw)


def dechirp_spectrum(x, sf, os=1, *, up=True, pad=1) -> np.ndarray:
    """Power spectrum |FFT|^2 (N*pad bins) of one symbol window ``x`` (N*os samples) dechirped at the critical rate."""
    N = 1 << int(sf)
    c = _crit_chirp(int(sf))
    z = np.asarray(x, np.complex64)[:N * os:os] * (np.conj(c) if up else c)
    Y = sfft.fft(z, n=N * pad)
    return (Y.real ** 2 + Y.imag ** 2).astype(np.float32)


# ================================================================================================ channel filter
class ChannelFilter:
    """Stateful mix + low-pass + rational resample: wideband IQ -> channel IQ at ``fs_out = oversample * bw``."""

    def __init__(self, fs_in, offset_hz, bw, oversample=2):
        self.fs_in = float(fs_in)
        self.offset_hz = float(offset_hz)
        self.bw = float(bw)
        self.oversample = oversample
        target = float(oversample) * self.bw
        fr = Fraction(target / self.fs_in).limit_denominator(4000)
        self.up, self.down = fr.numerator, fr.denominator
        self.fs_out = self.fs_in * self.up / self.down
        self._n = 0                                   # input samples consumed (oscillator phase)
        self._w = 2 * np.pi * self.offset_hz / self.fs_in
        self._B = 4096
        self._osc = np.exp(-1j * self._w * np.arange(self._B)).astype(np.complex64)
        if self.up == self.down:
            self._h = None
            self._H = 0
        else:
            fp = min(0.55 * self.bw, 0.425 * self.fs_out)
            # stop edge: also keeps the 200 kHz-spaced neighbours (EU868) out, since the detector decimates by `oversample`
            fstop = max(min(self.fs_out - fp, 1.1 * self.bw), fp * 1.3)
            fs_up = self.fs_in * self.up
            nyq = fs_up / 2.0
            ntaps, beta = signal.kaiserord(65.0, (fstop - fp) / nyq)
            ntaps = max(ntaps | 1, 3)
            self._h = signal.firwin(ntaps, 0.5 * (fp + fstop) / nyq, window=("kaiser", beta)).astype(np.float32)
            half = ntaps // 2
            self._H = int(math.ceil(half / self.up / self.down) + 1) * self.down
        self._fir = None if self._h is None else NativeFir(self._h * self.up, self.up)
        self._pend = np.zeros(0, np.complex64)
        self._primed = False

    def _mix(self, x: np.ndarray) -> np.ndarray:
        n = len(x)
        if self.offset_hz == 0.0 or n == 0:
            return x.astype(np.complex64, copy=False)
        lib = native.get("dsp")
        if lib:
            x, y = np.ascontiguousarray(x), np.empty(n, np.complex64)
            lib.dsp_mix(x.ctypes.data, n, -math.fmod(self._w * self._n, 2 * math.pi), -self._w, y.ctypes.data)
            self._n += n
            return y
        B = self._B
        nb = -(-n // B)
        pad = np.zeros(nb * B, np.complex64)
        pad[:n] = x
        k = self._n + np.arange(nb, dtype=np.float64) * B
        ph = np.exp(-1j * np.mod(self._w * k, 2 * np.pi)).astype(np.complex64)
        y = pad.reshape(nb, B) * (self._osc[None, :] * ph[:, None])
        self._n += n
        return y.reshape(-1)[:n]

    def process(self, iq) -> np.ndarray:
        x = self._mix(np.asarray(iq, np.complex64).ravel())
        if self._h is None:
            return x
        D, H = self.down, self._H
        if not self._primed:
            self._pend = np.concatenate([np.zeros(H, np.complex64), self._pend])
            self._primed = True
        self._pend = np.concatenate([self._pend, x])
        # buffer layout: [history H][region R (multiple of D)][lookahead H]
        R = ((len(self._pend) - 2 * H) // D) * D
        if R <= 0:
            return np.zeros(0, np.complex64)
        buf = self._pend[:R + 2 * H]
        a = (H * self.up) // D
        lib = native.get("dsp")
        if lib:
            out = self._fir.run(lib, buf, a * D + (len(self._h) - 1) // 2, D, (R * self.up) // D)
        else:
            out = signal.resample_poly(buf, self.up, self.down, window=self._h)[a:a + (R * self.up) // D]
        self._pend = self._pend[R:]
        return out.astype(np.complex64, copy=False)


# ================================================================================================ calibration
_P_HIT = 0.08


def _power(z: np.ndarray, pad: int) -> np.ndarray:
    Y = sfft.fft(z, n=pad * z.shape[1], axis=1)
    return Y.real ** 2 + Y.imag ** 2


def _ratio(P: np.ndarray):
    """peak / mean(others) per row, peak index, mean noise bin."""
    m, M = P.shape
    k = P.argmax(axis=1)
    pk = P[np.arange(m), k]
    tot = P.sum(axis=1)
    idx = (k[:, None] + np.arange(-3, 4)[None, :]) % M
    near = np.take_along_axis(P, idx, axis=1).sum(axis=1)
    noise = np.maximum((tot - near) / (M - 7), 1e-30)
    return pk / noise, k, noise


@lru_cache(maxsize=64)
def _calib(sf: int, os_: int = 1):
    """(threshold, median) of the best-phase peak/mean-of-rest for noise-only 2x padded dechirp spectra.

    Monte Carlo with a fixed seed on white noise sampled at ``os_`` x bw (conservative: a real channel filter
    correlates the decimation phases, which lowers the false hit rate)."""
    N = 1 << sf
    rng = np.random.default_rng(777 + sf)
    out = []
    trials = 320
    step = max(1, 65536 // (N * os_))
    for i in range(0, trials, step):
        m = min(step, trials - i)
        z = (rng.standard_normal((m, N * os_)) + 1j * rng.standard_normal((m, N * os_))).astype(np.complex64)
        best = None
        for r in range(os_):
            rr = _ratio(_power(z[:, r::os_], 2))[0]
            best = rr if best is None else np.maximum(best, rr)
        out.append(best)
    r = np.concatenate(out)
    return float(np.quantile(r, 1.0 - _P_HIT)), float(np.median(r))


def _wrap(x, N):
    return (x + N / 2.0) % N - N / 2.0


# ================================================================================================ detector
_SCAN, _TRACK, _DEMOD = 0, 1, 2


class Detector:
    """Streaming LoRa chirp / packet detector on channel IQ (``fs = oversample * bw``).

    Extra (beyond the spec): ``freq_hz`` (copied into events), ``t0`` (fixed epoch of sample 0; default wall clock),
    ``collect_lines`` / ``view_sf`` / ``pop_lines()`` for the live dechirp view, ``reset()``, ``total_samples``.
    ``sync_word``: if given, packets with another sync word are dropped.
    """

    TRACK_ALPHA = 0.05
    TRACK_BETA = 0.0005
    BLOCK = 256                                       # noise / activity block (samples)

    def __init__(self, bw, fs, sf_candidates=range(7, 13), sync_word=None, *, freq_hz=0.0, t0=None,
                 clock=time.time, collect_lines=False):
        self.bw, self.fs = float(bw), float(fs)
        os_ = self.fs / self.bw
        if abs(os_ - round(os_)) > 1e-6 or round(os_) < 1:
            raise ValueError("fs must be an integer multiple of bw")
        self.os = int(round(os_))
        self.sfs = sorted({int(s) for s in sf_candidates})
        self.sync_word = sync_word
        self.ldro = None                              # forced low-data-rate optimisation (None = automatic)
        self.freq_hz = float(freq_hz)
        self.t0, self._clock = t0, clock
        self.collect_lines = collect_lines
        self.view_sf = None                           # SF whose dechirp lines are collected (None: best_sf / lowest)
        self.last_packet_spectra = None               # (n_symbols, 2**sf) float16 dB over the noise floor
        self._lines = collections.deque(maxlen=512)
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self):
        self._arr = np.zeros(1 << 16, np.complex64)      # growing sample store; valid part is _arr[:_n]
        self._n = 0
        self._base = 0
        self._state = _SCAN
        self._lock = None
        self._pos = {sf: 0 for sf in self.sfs}
        self._hist = {sf: collections.deque(maxlen=5) for sf in self.sfs}
        self._score = {sf: 0.0 for sf in self.sfs}
        self._noise_lin = None
        self._ema = None
        self._act = 0.0
        self._blk_sum, self._blk_n = 0.0, 0
        self._conf_hold = 0.0
        self._locked_sf = None
        self._cfo_last = None
        self._cfo_age = 0.0
        self._best = (None, 0.0)
        self._floor = None

    def resume(self, base: int, noise: float, sf: int, last: int, hits: list, ref: float) -> None:
        """Start on a preamble that somebody else found (``gateway.py``): the next samples given are those from stream position ``base``,
        ``hits`` the starts of the windows with the preamble, ``last`` the start of the last of them and ``ref`` their bin."""
        self.reset()
        self._base = int(base)
        self._pos = {s: int(base) for s in self.sfs}
        self._noise_lin = self._ema = max(float(noise), 1e-12)
        Ns = (1 << sf) * self.os
        self._lock = {"sf": sf, "N": 1 << sf, "Ns": Ns, "W": last, "next": last + Ns, "hits": list(hits), "since_up": 0, "ref_bin": ref}
        self._floor = min(hits) - 3 * Ns
        self._state = _TRACK
        self._locked_sf = sf

    @property
    def _buf(self) -> np.ndarray:
        return self._arr[:self._n]

    @property
    def total_samples(self) -> int:
        return self._base + self._n

    def _append(self, x: np.ndarray):
        need = self._n + len(x)
        if need > len(self._arr):
            new = np.empty(max(2 * len(self._arr), need), np.complex64)
            new[:self._n] = self._arr[:self._n]
            self._arr = new
        self._arr[self._n:need] = x
        self._n = need

    def _noise_floor_lin(self) -> float:
        return self._noise_lin if self._noise_lin else 1e-12

    # ------------------------------------------------------------------ public
    def process(self, iq) -> list:
        x = np.asarray(iq, np.complex64).ravel()
        if len(x) == 0:
            return []
        self._update_noise(x)
        self._append(x)
        events = []
        while True:
            if self._state == _SCAN:
                if not self._scan():
                    break
            elif self._state == _TRACK:
                if not self._track():
                    break
            else:
                ev = self._demod()
                if ev is None:
                    break
                events.append(ev)
        self._trim()
        return events

    def stats(self) -> dict:
        nl = self._noise_floor_lin()
        scores = {sf: round(float(self._score[sf]), 2) for sf in self.sfs}
        best, conf = None, 0.0
        if self._locked_sf is not None and self._conf_hold > 0:
            best, conf = self._locked_sf, 1.0
        else:
            ranked = sorted(self.sfs, key=lambda s: -self._score[s])
            if ranked:
                b = ranked[0]
                s1 = self._score[b]
                s2 = self._score[ranked[1]] if len(ranked) > 1 else 0.0
                if s1 >= 4.0:
                    best = b
                    conf = float(np.clip((s1 - 3.0) / 9.0, 0, 1) * np.clip((s1 - s2) / 4.0, 0, 1))
        self._best = (best, conf)
        cfo = self._cfo_last if (self._cfo_age < 30.0 and self._cfo_last is not None) else None
        return {"noise_db": round(10 * math.log10(nl), 2), "activity": round(float(self._act), 3),
                "sf_scores": scores, "best_sf": best, "sf_confidence": round(conf, 3),
                "cfo_hz": None if cfo is None else round(float(cfo), 1)}

    def pop_lines(self):
        """Dechirp lines collected since the last call: list of (sf, uint8[2**sf]) (dB over noise, 0..60 -> 0..255)."""
        out = list(self._lines)
        self._lines.clear()
        return out

    # ------------------------------------------------------------------ noise / activity
    def _update_noise(self, x):
        B = self.BLOCK
        p = (x.real.astype(np.float32) ** 2 + x.imag.astype(np.float32) ** 2)
        dt_chunk = len(x) / self.fs
        self._cfo_age += dt_chunk
        self._conf_hold = max(0.0, self._conf_hold - dt_chunk)
        dec = math.exp(-dt_chunk / 2.0)
        for sc in self._score:
            self._score[sc] *= dec
        frozen = self._state != _SCAN
        i = 0
        n = len(p)
        sums = []
        if self._blk_n:
            take = min(B - self._blk_n, n)
            self._blk_sum += float(p[:take].sum())
            self._blk_n += take
            i = take
            if self._blk_n == B:
                sums.append(self._blk_sum / B)
                self._blk_sum, self._blk_n = 0.0, 0
        nb = (n - i) // B
        if nb:
            sums.extend(p[i:i + nb * B].reshape(nb, B).mean(axis=1).tolist())
            i += nb * B
        if i < n:
            self._blk_sum += float(p[i:].sum())
            self._blk_n += n - i
        a_act = 1.0 - math.exp(-B / self.fs / 2.0)
        for v in sums:
            if self._ema is None:
                self._ema = v
                self._noise_lin = max(v, 1e-12)
            else:
                self._ema += 0.1 * (v - self._ema)
            if self._ema < self._noise_lin:
                self._noise_lin = max(self._ema, 1e-12)
            elif not frozen:
                self._noise_lin *= 1.0001
            self._act += a_act * ((1.0 if self._ema > 2.5 * self._noise_lin else 0.0) - self._act)

    # ------------------------------------------------------------------ helpers
    def _phase_views(self, W: int, sf: int):
        """The ``os`` decimation phases (N samples each) of the window starting at integer sample W."""
        N = 1 << sf
        Ns = N * self.os
        i = W - self._base
        return [self._buf[i + r:i + Ns:self.os] for r in range(self.os)]

    def _aligned(self, P: float, sf: int) -> np.ndarray:
        """N critically sampled samples starting at the fractional sample position P (cubic Lagrange)."""
        N = 1 << sf
        Ns = N * self.os
        i0 = int(math.floor(P))
        mu = P - i0
        i = i0 - self._base
        b = self._buf
        if mu < 1e-6:
            return b[i:i + Ns:self.os]
        w = (-mu * (mu - 1) * (mu - 2) / 6.0, (mu + 1) * (mu - 1) * (mu - 2) / 2.0,
             -(mu + 1) * mu * (mu - 2) / 2.0, (mu + 1) * mu * (mu - 1) / 6.0)
        out = np.float32(w[0]) * b[i - 1:i - 1 + Ns:self.os]
        for kk in (1, 2, 3):
            out = out + np.float32(w[kk]) * b[i - 1 + kk:i - 1 + kk + Ns:self.os]
        return out

    def _can_align(self, P: float, sf: int) -> bool:
        Ns = (1 << sf) * self.os
        i0 = int(math.floor(P))
        return i0 - 1 >= self._base and i0 + Ns + 2 <= self.total_samples

    @staticmethod
    def _parabolic(a: np.ndarray, k: int) -> float:
        M = len(a)
        l, c, r = np.log(a[(k - 1) % M] + 1e-30), np.log(a[k] + 1e-30), np.log(a[(k + 1) % M] + 1e-30)
        den = l - 2 * c + r
        d = 0.5 * (l - r) / den if den < 0 else 0.0
        return k + max(-0.5, min(0.5, d))

    def _frac_bin(self, z: np.ndarray, N: int) -> float:
        """Fractional peak bin of dechirped window ``z`` (8x zero padded FFT + parabolic interpolation)."""
        a = np.abs(sfft.fft(z, n=8 * N))
        return (self._parabolic(a, int(a.argmax())) / 8.0) % N

    def _frac_near(self, z: np.ndarray, N: int, center: float, half: float = 2.0) -> float:
        """Fractional peak bin restricted to ``center +- half`` bins (8x zero padded FFT + parabolic)."""
        M = 8 * N
        a = np.abs(sfft.fft(z, n=M))
        idx = (np.arange(-int(half * 8), int(half * 8) + 1) + int(round(center * 8))) % M
        k = int(idx[int(a[idx].argmax())])
        return (self._parabolic(a, k) / 8.0) % N

    def _frac_sum(self, zs, N: int) -> float:
        """Fractional peak bin of the power spectrum summed over several aligned dechirped windows."""
        acc = None
        for z in zs:
            a = np.abs(sfft.fft(z, n=8 * N)) ** 2
            acc = a if acc is None else acc + a
        return (self._parabolic(np.sqrt(acc), int(acc.argmax())) / 8.0) % N

    def _frac_best(self, W: int, sf: int, up: bool) -> float:
        """Fractional peak bin as seen from window start W, using the decimation phase with the strongest peak
        (a fractional timing offset splits the peak because the two chirp segments lose phase coherence)."""
        N = 1 << sf
        c = _crit_chirp(sf)
        cc = np.conj(c) if up else c
        best = None
        for r, x in enumerate(self._phase_views(W, sf)):
            a = np.abs(sfft.fft(x * cc, n=8 * N))
            k = int(a.argmax())
            if best is None or a[k] > best[0]:
                best = (a[k], a, k, r)
        _pk, a, k, r = best
        f = self._parabolic(a, k) / 8.0
        return (f - r / self.os if up else f + r / self.os) % N

    def _ratio_best(self, W: int, sf: int, up: bool):
        """(ratio, bin seen from W) of the best decimation phase of the window at integer sample W."""
        N = 1 << sf
        c = _crit_chirp(sf)
        cc = np.conj(c) if up else c
        z = np.stack([x * cc for x in self._phase_views(W, sf)])
        ra, k, _n = _ratio(_power(z, 2))
        j = int(ra.argmax())
        b = k[j] / 2.0
        return float(ra[j]), ((b - j / self.os) if up else (b + j / self.os)) % N

    def _ud(self, W: int, sf: int):
        ru, bu = self._ratio_best(W, sf, True)
        rd, bd = self._ratio_best(W, sf, False)
        return ru, bu, rd, bd

    # ------------------------------------------------------------------ scan
    def _scan(self) -> bool:
        end = self.total_samples
        cands = []
        view = self.view_sf if self.view_sf in self.sfs else (self._best[0] or self.sfs[0])
        for sf in self.sfs:
            N = 1 << sf
            Ns = N * self.os
            pos = self._pos[sf]
            m = (end - pos) // Ns
            if m <= 0:
                continue
            thr, med = _calib(sf, self.os)
            med_db = 10 * math.log10(med)
            c = np.conj(_crit_chirp(sf))
            m = min(m, 512)
            i0 = pos - self._base
            seg = self._buf[i0:i0 + m * Ns].reshape(m, Ns)
            ratio = k = noise = P = rsel = None
            for r in range(self.os):
                P_r = _power(seg[:, r::self.os] * c, 2)
                ra, ka, na = _ratio(P_r)
                if ratio is None:
                    ratio, k, noise, P, rsel = ra, ka, na, P_r, np.zeros(m, np.int64)
                else:
                    upd = ra > ratio
                    if upd.any():
                        ratio = np.where(upd, ra, ratio)
                        k = np.where(upd, ka, k)
                        noise = np.where(upd, na, noise)
                        rsel = np.where(upd, r, rsel)
                        P = np.where(upd[:, None], P_r, P)
            bins = (k / 2.0 - rsel / self.os) % N
            hist = self._hist[sf]
            trig = None
            for i in range(m):
                r_ = float(ratio[i])
                hit = r_ > thr
                ex = 10 * math.log10(max(r_, 1e-9)) - med_db
                if ex > self._score[sf]:
                    self._score[sf] = ex
                hist.append((hit, float(bins[i])))
                if self.collect_lines and sf == view:
                    self._push_line(sf, P[i], noise[i])
                if hit:
                    hits = [b for h, b in hist if h]
                    if len(hits) >= 4:
                        med_b = self._circ_median(hits, N)
                        if sum(1 for b in hits if abs(_wrap(b - med_b, N)) <= 1.5) >= 4:
                            trig = i
                            cands.append((pos + (i + 1) * Ns, -float(np.mean(ratio[max(0, i - 4):i + 1])), sf,
                                          pos + i * Ns))
                            break
            self._pos[sf] = pos + (m if trig is None else trig + 1) * Ns
        if cands:
            cands.sort()
            _, _, sf, Wt = cands[0]
            self._begin_track(sf, Wt)
            return True
        return any(end - self._pos[sf] >= (1 << sf) * self.os for sf in self.sfs)

    @staticmethod
    def _circ_median(bins, N):
        ref = bins[0]
        rel = [_wrap(b - ref, N) for b in bins]
        return (ref + float(np.median(rel))) % N

    def _push_line(self, sf, P, noise):
        db = 10 * np.log10(np.maximum(P[::2], 1e-30) / max(float(noise), 1e-30))
        self._lines.append((sf, np.clip(db * (255.0 / 60.0), 0, 255).astype(np.uint8)))

    # ------------------------------------------------------------------ track (preamble -> SFD)
    def _begin_track(self, sf, Wt):
        N, Ns = 1 << sf, (1 << sf) * self.os
        hist = list(self._hist[sf])
        ref = self._circ_median([b for h, b in hist if h], N)
        hit_w = [Wt - (len(hist) - 1 - i) * Ns for i, (h, b) in enumerate(hist)
                 if h and abs(_wrap(b - ref, N)) <= 1.5]
        self._lock = {"sf": sf, "N": N, "Ns": Ns, "W": Wt, "next": Wt + Ns, "hits": hit_w, "since_up": 0,
                      "ref_bin": ref}
        self._floor = min(hit_w) - 3 * Ns
        self._state = _TRACK
        self._locked_sf = sf

    def _to_scan(self, end):
        end = int(end)
        for sf in self.sfs:
            Ns = (1 << sf) * self.os
            self._pos[sf] = -(-end // Ns) * Ns
            self._hist[sf].clear()
        self._lock = None
        self._state = _SCAN
        self._floor = None

    def _track(self) -> bool:
        lk = self._lock
        sf, N, Ns = lk["sf"], lk["N"], lk["Ns"]
        thr, _ = _calib(sf, self.os)
        end = self.total_samples
        if lk.get("pending") is not None:
            res = self._start_sfd(lk["pending"])
            if res is not None:
                return res
        while lk["next"] + Ns <= end:
            W = lk["next"]
            lk["next"] += Ns
            ru, bu, rd, bd = self._ud(W, sf)
            if self.collect_lines:
                P = _power((self._view(W, Ns) * np.conj(_crit_chirp(sf)))[None, :], 2)
                self._push_line(sf, P[0], _ratio(P)[2][0])
            if rd > thr and rd > ru and len(lk["hits"]) >= 3:
                # candidate SFD window; take the strongest of up to 3 consecutive candidates (plateau of the SFD)
                cand = lk.get("cand")
                if cand is None:
                    lk["cand"] = [(rd, W), 1]
                else:
                    cand[1] += 1
                    cand[0] = max(cand[0], (rd, W))
                if lk["cand"][1] < 3:
                    continue
            if lk.get("cand") is not None:
                Wc = lk["cand"][0][1]
                lk["cand"] = None
                res = self._start_sfd(Wc)                      # None = rejected, keep tracking
                if res is not None:
                    return res
                if rd > thr and rd > ru:
                    continue
            if ru > thr and abs(_wrap(bu - lk["ref_bin"], N)) <= 2.0:
                lk["hits"].append(W)
                lk["since_up"] = 0
            else:
                lk["since_up"] += 1
                if lk["since_up"] > 6:
                    self._to_scan(lk["next"])
                    return True
        return False

    def _view(self, W: int, Ns: int):
        i = W - self._base
        return self._buf[i:i + Ns:self.os]

    def _start_sfd(self, Wd) -> bool:
        lk = self._lock
        sf, N, Ns, os_ = lk["sf"], lk["N"], lk["Ns"], self.os
        c = _crit_chirp(sf)
        if self.total_samples < Wd + 3 * Ns + 4:            # need the whole SFD after the coarse estimate
            lk["pending"] = Wd
            return False
        lk["pending"] = None
        hits = [w for w in lk["hits"] if w >= self._base][-10:]
        if len(hits) < 3:
            return None
        bu = [self._frac_best(w, sf, True) for w in hits]
        rel = np.array([_wrap(b - bu[-1], N) for b in bu])
        gi = np.array([(w - Wd) / Ns for w in hits], np.float64)         # window index relative to Wd (negative)
        if len(hits) >= 4:
            slope, icpt = np.polyfit(gi, rel, 1)
            slope = float(np.clip(slope, -0.5, 0.5))
            b_up = (bu[-1] + icpt) % N
        else:
            slope, b_up = 0.0, (bu[-1] + float(np.mean(rel))) % N
        b_dn = self._frac_best(Wd, sf, False)
        d = (b_up - b_dn) % N
        best = None
        for s in (d / 2.0, d / 2.0 + N / 2.0):
            cfo = _wrap(b_up - s, N)
            if best is None or abs(cfo) < abs(best[1]):
                best = (s % N, cfo)
        s_bins, cfo_bins = best
        S = Wd - s_bins * os_                                            # float sample index of the SFD start (mod Ns)
        # resolve the one-symbol ambiguity with up/down energy of the neighbouring aligned windows
        for _ in range(3):
            W = int(round(S))
            if W + Ns + os_ > self.total_samples:
                break
            ru, _a, rd, _b = self._ud(W, sf)
            if ru > rd:
                S += Ns
            else:
                break
        for _ in range(3):
            W = int(round(S)) - Ns
            if W - 2 * Ns < self._base:
                break
            ru, _a, rd, _b = self._ud(W, sf)
            if rd > ru:
                S -= Ns
            else:
                break
        if int(round(S)) - 3 * Ns < self._base:
            return None
        # preamble length: aligned windows backwards from the first sync symbol
        npre, miss, k = 0, 0, 1
        thr_p = 0.6 * _calib(sf, os_)[0]
        while self._can_align(S - 2 * Ns - k * Ns, sf):
            z = self._aligned(S - 2 * Ns - k * Ns, sf) * np.conj(c)
            r, kk_, _nn = _ratio(_power(z[None, :], 2))
            ok = float(r[0]) > thr_p and abs(_wrap(kk_[0] / 2.0 - cfo_bins, N)) <= 2.0
            if ok:
                npre, miss = k, 0
            else:
                miss += 1
                if miss >= 2:
                    break
            k += 1
        npre = max(npre, len(hits))
        # refine S, cfo and the timing drift on windows aligned to the coarse boundaries: window j sits at S + j*Ns,
        # preamble up-chirps at j <= -3, the two SFD down-chirps at j = 0, 1. Up bin = cfo + eps0 + rho*j,
        # down bin = cfo - eps0 - rho*j (rho = timing drift in bins per symbol, eps0 = residual offset at S).
        for _it in range(3):
            ju = [-2 - kk for kk in range(1, min(npre, 8) + 1) if self._can_align(S + (-2 - kk) * Ns, sf)]
            jd = [jj for jj in (0, 1) if self._can_align(S + jj * Ns, sf)]
            if len(ju) < 2 or not jd:
                break
            du = np.array([_wrap(self._frac_near(self._aligned(S + j * Ns, sf) * np.conj(c), N, cfo_bins) - cfo_bins, N)
                           for j in ju])
            dd = np.array([_wrap(self._frac_near(self._aligned(S + j * Ns, sf) * c, N, cfo_bins) - cfo_bins, N)
                           for j in jd])
            if len(ju) >= 4:
                rho, a_u = np.polyfit(np.array(ju, np.float64), du, 1)
                rho = float(np.clip(rho, -0.5, 0.5))
                a_u = float(np.mean(du - rho * np.array(ju)))
            else:
                rho, a_u = 0.0, float(np.mean(du))
            a_d = float(np.mean(dd + rho * np.array(jd)))
            cfo_bins += 0.5 * (a_u + a_d)
            S -= 0.5 * (a_u - a_d) * os_
            slope = rho
        # validate the SFD hypothesis on windows aligned to the refined boundary (rejects noise candidates)
        if not all(self._can_align(S + jj * Ns, sf) for jj in (0, 1)):
            return None
        thr_v = 0.75 * _calib(sf, os_)[0]
        ok_d = 0
        for jj in (0, 1):
            r_, k_, _n = _ratio(_power((self._aligned(S + jj * Ns, sf) * c)[None, :], 2))
            ok_d += float(r_[0]) > thr_v and abs(_wrap(k_[0] / 2.0 - cfo_bins, N)) <= 2.0
        if ok_d < 1:
            return None
        nu = ok_u = 0
        for kk in range(1, min(npre, 8) + 1):
            if not self._can_align(S - 2 * Ns - kk * Ns, sf):
                continue
            r_, k_, _n = _ratio(_power((self._aligned(S - 2 * Ns - kk * Ns, sf) * np.conj(c))[None, :], 2))
            nu += 1
            ok_u += float(r_[0]) > thr_v and abs(_wrap(k_[0] / 2.0 - cfo_bins, N)) <= 2.0
        if nu < 3 or ok_u < 0.5 * nu:
            return None
        if self.freq_hz > 1e6:
            # TX and RX clocks both come from one crystal each, so carrier and symbol clock errors are the same
            # fraction: timing drift (bins/symbol) = cfo_hz / fc * N = cfo_bins * bw / fc
            slope = float(np.clip(cfo_bins * self.bw / self.freq_hz, -0.5, 0.5))
        # sync word (windows aligned to the estimated symbol boundaries)
        ids = []
        for kk in (2, 1):
            f = self._frac_bin(self._aligned(S - kk * Ns, sf) * np.conj(c), N)
            ids.append(_wrap(f - cfo_bins, N) % N)

        def nib(v):
            q = int(round(v / 8.0))
            return q if (abs(v - 8 * q) <= 2.5 and 0 <= q <= 15) else None

        n1, n2 = nib(ids[0]), nib(ids[1])
        sync = ((n1 << 4) | n2) if (n1 is not None and n2 is not None) else None
        if self.sync_word is not None and sync != self.sync_word:
            self._to_scan(S + 2.25 * Ns)
            return True
        # measurements over preamble + sync
        i0 = max(int(round(S - (npre + 2) * Ns)), self._base)
        seg = self._buf[i0 - self._base:int(round(S)) - self._base]
        ptot = float(np.mean(seg.real.astype(np.float64) ** 2 + seg.imag.astype(np.float64) ** 2)) if len(seg) else 0.0
        ratios = [self._ratio_best(w, sf, True)[0] for w in hits[-6:]]
        r_med = float(np.median(ratios))
        snr = min(float(os_), 1.1) * max(r_med - 1.0, 1e-3) / N
        sig = max(ptot - self._noise_floor_lin(), ptot * 0.01, 1e-12)
        lk.update(S=S, cfo=cfo_bins, rate=slope, tau=2.25 * slope, cfo0=cfo_bins, sync=sync, npre=npre, snr_db=10 * math.log10(snr),
                  rssi=10 * math.log10(sig), P0=S + 2.25 * Ns, syms=[], spectra=[], R=[], total=None, low=0,
                  noise_ref=None, p_start=S - (npre + 2) * Ns)
        self._cfo_last = cfo_bins * self.bw / N
        self._cfo_age = 0.0
        self._conf_hold = 3.0
        self._state = _DEMOD
        self._floor = int(math.floor(S + 2.25 * Ns)) - Ns - 4
        return True

    # ------------------------------------------------------------------ payload demod
    def _demod(self):
        lk = self._lock
        sf, N, Ns, os_ = lk["sf"], lk["N"], lk["Ns"], self.os
        down = np.conj(_crit_chirp(sf))
        ar = np.arange(N)
        thr, _ = _calib(sf, self.os)
        cap = phy.n_frame_symbols(sf, 255, 4, True, True, self.ldro, self.bw) if 7 <= sf <= 12 else 4096
        while True:
            j = len(lk["syms"])
            if (lk["total"] is not None and j >= lk["total"]) or j >= cap:
                return self._finish(lk["total"] is None)
            P = lk["P0"] + j * Ns - lk["tau"] * os_              # window start follows the tracked timing drift
            if not self._can_align(P, sf):
                return None
            x = self._aligned(P, sf)
            theta = lk["cfo"]
            z = x * down * np.exp(-2j * np.pi * theta / N * ar).astype(np.complex64)
            Z = sfft.fft(z)
            Pw = Z.real ** 2 + Z.imag ** 2
            k = int(Pw.argmax())
            nb = (k + np.arange(-1, 2)) % N
            noise = max(float(Pw.sum() - Pw[nb].sum()) / (N - 3), 1e-30)
            ratio_sym = float(Pw[k]) / noise
            zl, zc, zr = Z[(k - 1) % N], Z[k], Z[(k + 1) % N]
            den = 2 * zc - zl - zr
            e = float(np.clip(((zl - zr) / den).real, -0.5, 0.5)) if abs(den) > 1e-20 else 0.0
            lk["cfo"] += self.TRACK_ALPHA * e                    # static carrier error
            lk["rate"] += self.TRACK_BETA * e                    # timing drift (bins / symbol, sampling clock offset)
            lk["tau"] += lk["rate"]
            lk["syms"].append(k)
            if lk["noise_ref"] is None:
                lk["noise_ref"] = noise
            lk["spectra"].append((10 * np.log10(np.maximum(Pw, 1e-30) / lk["noise_ref"])).astype(np.float16))
            if self.collect_lines:
                self._lines.append((sf, np.clip(10 * np.log10(np.maximum(Pw, 1e-30) / noise) * (255.0 / 60.0),
                                                0, 255).astype(np.uint8)))
            lk["R"].append(ratio_sym)
            self._floor = max(int(math.floor(P)) - Ns - 4, self._base)
            lk["low"] = lk["low"] + 1 if ratio_sym < 0.9 * thr else 0
            if len(lk["syms"]) == 8 and 7 <= sf <= 12:
                hd = phy.decode_packet(lk["syms"], sf, self.bw, self.ldro)
                if hd is not None and hd["header_ok"]:
                    lk["total"] = hd["n_symbols"]
            if lk["total"] is None and len(lk["syms"]) > 8 and lk["low"] >= 3:
                return self._finish(True)

    def _finish(self, energy_end: bool):
        lk = self._lock
        sf, N, Ns = lk["sf"], lk["N"], lk["Ns"]
        thr, _ = _calib(sf, self.os)
        n = len(lk["syms"])
        syms, spec, ratios = list(lk["syms"]), list(lk["spectra"]), list(lk["R"])
        cfo_hz = lk["cfo0"] * self.bw / N
        if energy_end:
            while len(syms) > 8 and ratios[len(syms) - 1] < 0.9 * thr:
                syms.pop(); spec.pop(); ratios.pop()
        decoded = phy.decode_packet(syms, sf, self.bw, self.ldro) if 7 <= sf <= 12 else None
        if self.t0 is not None:
            t = self.t0 + lk["p_start"] / self.fs
        else:
            t = self._clock() - (self.total_samples - lk["p_start"]) / self.fs
        dur = (lk["npre"] + 4.25 + len(syms)) * Ns / self.fs * 1000.0
        ev = {"kind": "packet", "t": float(t), "freq_hz": self.freq_hz, "bw": int(self.bw), "sf": int(sf),
              "cfo_hz": float(cfo_hz), "snr_db": float(lk["snr_db"]),
              "rssi_dbfs": float(lk["rssi"]), "preamble_syms": int(lk["npre"]), "sync_word": lk["sync"],
              "tau_bins": float(lk["tau"]), "timing_rate": float(lk["rate"]),
              "duration_ms": float(dur), "symbols": [int(s) for s in syms], "decoded": decoded,
              # absolute channel-sample indices (same base as ``total_samples``): preamble start, SFD start,
              # first payload symbol, end of the last symbol
              "start_sample": int(round(lk["p_start"])), "sync_sample": float(lk["S"]),
              "payload_sample": float(lk["P0"]), "end_sample": int(round(lk["P0"] + n * Ns))}
        if spec:
            self.last_packet_spectra = np.stack(spec).astype(np.float16)
        self._to_scan(lk["P0"] + n * Ns)
        self._conf_hold = 3.0
        return ev

    # ------------------------------------------------------------------ buffer retention
    def _trim(self):
        end = self.total_samples
        if self._state == _SCAN:
            maxNs = max((1 << sf) * self.os for sf in self.sfs)
            keep_from = min(min(self._pos.values()), end) - 14 * maxNs
        else:
            keep_from = self._floor if self._floor is not None else end
        keep_from = max(int(keep_from), self._base)
        if keep_from > self._base:
            start = keep_from - self._base
            m = self._n - start
            if m > 0:
                self._arr[:m] = self._arr[start:self._n].copy()
            self._n = max(m, 0)
            self._base = keep_from


# ================================================================================================ chirp STFT (UI)
def stft_params(sf, bw, fs, res="med"):
    """(win, hop, nfft) in samples for the chirp view. ``res``: low | med | high."""
    Ns = _n_samples(sf, bw, fs)
    div, ov, pad = {"low": (16, 4, 2), "med": (12, 8, 4), "high": (8, 16, 4)}.get(res, (12, 8, 4))
    win = max(16, Ns // div)
    hop = max(1, win // ov)
    nfft = 1
    while nfft < win * pad:
        nfft <<= 1
    return win, hop, min(nfft, 4096)


def chirp_stft(iq, sf, bw, fs, *, res="med", dechirp=False, grid0=0, max_cols=2400):
    """Spectrogram (dB) of channel IQ for the chirp view.

    Plain: Hann STFT, frequency rows ascending over -bw/2..+bw/2 (the chirp band). ``dechirp``: the signal is first
    multiplied by the conjugate base chirp on a symbol grid starting at sample ``grid0`` (relative to ``iq[0]``);
    a symbol of value s then is a tone at s/2**sf of the band, rows ascending over 0..bw (the folded spectrum).
    Returns ``(db float32[rows, cols], win, hop)``; column j covers samples ``j*hop .. j*hop+win``.
    """
    x = np.asarray(iq, np.complex64).ravel()
    win, hop, nfft = stft_params(sf, bw, fs, res)
    if len(x) > win + (max_cols - 1) * hop:
        hop = int(math.ceil((len(x) - win) / (max_cols - 1)))
    if dechirp:
        Ns = _n_samples(sf, bw, fs)
        dn = downchirp(sf, bw, fs)
        k = (np.arange(len(x)) - int(grid0)) % Ns
        x = x * dn[k]
    if len(x) < win:
        x = np.concatenate([x, np.zeros(win - len(x), np.complex64)])
    ncol = 1 + (len(x) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(ncol)[:, None]
    w = np.hanning(win).astype(np.float32)
    X = sfft.fft(x[idx] * w, n=nfft, axis=1)
    P = X.real ** 2 + X.imag ** 2
    P = np.fft.fftshift(P, axes=1)                    # ascending frequency, DC at nfft/2
    if dechirp:
        # fold: tone frequency modulo bw (aliasing halves coincide for the critical-rate dechirp)
        os_ = max(1, int(round(fs / bw)))
        P = P.reshape(ncol, os_, nfft // os_).sum(axis=1)     # row i is at -fs/2 + i*df, modulo bw
        if os_ % 2:
            P = np.roll(P, P.shape[1] // 2, axis=1)           # make row 0 the tone at 0 Hz
    else:
        os_ = max(1, int(round(fs / bw)))
        lo = nfft // 2 - nfft // (2 * os_)
        P = P[:, lo:lo + nfft // os_]
    db = 10 * np.log10(P / float(w.sum()) ** 2 + 1e-20)
    return db.T.astype(np.float32), win, hop
