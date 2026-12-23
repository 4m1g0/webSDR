"""Radiosonde DSP: FFT channelizer for the whole capture, carrier finder and a generic (G)FSK burst modem.

``Channelizer``  overlap-save: one FFT of the full band per hop; every channel is then only an IFFT of a few bins, so ten channels
                 cost little more than one.  Works on fixed hops, so the results do not depend on how the input is split.
``CarrierFinder``  power spectrum -> carriers of plausible width (a sonde occupies 3-25 kHz).
``Modem``        header search on the FM discriminator (tolerates frequency error), fine frequency and timing from the header
                 waveform, then non-coherent multi-symbol detection of the bits with timing tracking.
"""
from __future__ import annotations

import numpy as np
from scipy import fft as sfft
from scipy import ndimage, signal

BASE_RATE = 48000.0                      # rate of a channel of BASE_BINS bins
BASE_BINS = 1024
BATCH = 10                               # hops handled together
FINE = 16                                # FFT bins per bin of the finder (750 Hz)


class Channelizer:
    """fs must be close to a multiple of 48 kHz (2.4 MS/s: x 50).  ``push`` returns batches of ``BATCH`` spectra."""

    def __init__(self, fs: float) -> None:
        self.fs = float(fs)
        self.down = max(1, round(fs / BASE_RATE))
        self.rate = fs / self.down                             # output rate for BASE_BINS bins
        self.n = self.down * BASE_BINS
        self.overlap = self.n // 8
        self.hop = self.n - self.overlap
        self.bin_hz = fs / self.n
        self._size = BATCH * self.hop
        self._buf = np.zeros(self.overlap + self._size, dtype=np.complex64)
        self._fill = self.overlap
        self.hops = 0                                          # hops of the batches returned so far

    def push(self, iq: np.ndarray):
        pos = 0
        while pos < len(iq):
            k = min(len(iq) - pos, len(self._buf) - self._fill)
            self._buf[self._fill:self._fill + k] = iq[pos:pos + k]
            self._fill += k
            pos += k
            if self._fill == len(self._buf):
                seg = np.lib.stride_tricks.sliding_window_view(self._buf, self.n)[::self.hop]
                spec = sfft.fft(seg, axis=1)
                first = self.hops
                self.hops += BATCH
                self._buf[:self.overlap] = self._buf[-self.overlap:]
                self._fill = self.overlap
                yield first, spec

    def bin_of(self, offset_hz: float) -> int:
        return round(offset_hz / self.bin_hz)

    def filter(self, half_hz: float, bins: int = BASE_BINS) -> np.ndarray:
        """Response of a low-pass (pass band +-half_hz) for ``extract``; its impulse response fits in the overlap."""
        h = signal.firwin(self.overlap | 1, half_hz, window=("kaiser", 5.6), fs=self.fs) if self.down > 1 or half_hz < self.fs / 2 \
            else np.ones(1)
        r = sfft.fft(h, self.n) * (bins / self.n)
        return np.concatenate((r[:bins // 2], r[-(bins // 2):])).astype(np.complex64)

    def extract(self, first: int, spec: np.ndarray, k0: int, h: np.ndarray) -> np.ndarray:
        """Baseband around bin ``k0`` at ``len(h) * bin_hz`` samples per second."""
        m = len(h)
        idx = (k0 + sfft.fftfreq(m, 1 / m).astype(np.int64)) % self.n
        y = sfft.ifft(spec[:, idx] * h, axis=1)[:, m // 8:]
        # the mixer runs on absolute time: hop starts at sample hop_no * (7/8 n) of the stream
        ph = np.mod(k0 * 7 * (first + np.arange(len(spec))), 8) / 8.0
        return (y * np.exp(-2j * np.pi * ph)[:, None]).astype(np.complex64).ravel()


class CarrierFinder:
    """Averages the spectra for about ``seconds`` and lists the carriers: dicts offset_hz, width_hz, snr_db (peak density over noise)."""

    def __init__(self, ch: Channelizer, seconds: float = 1.5, threshold_db: float = 3.0) -> None:
        self.ch, self.thr = ch, threshold_db
        self.need = max(1, round(seconds * ch.fs / ch.hop / BATCH))
        self.width = ch.bin_hz * FINE
        self._acc = np.zeros(ch.n, dtype=np.float64)
        self._cnt = 0
        self.excess: np.ndarray | None = None                  # last spectrum over the noise floor (linear, 0 = noise), centre in the middle
        self.floor_db = -120.0                                 # noise density, dBFS/Hz

    def push(self, spec: np.ndarray) -> bool:
        """True when a new spectrum is ready."""
        self._acc += (spec.real ** 2 + spec.imag ** 2).sum(axis=0)
        self._cnt += 1
        if self._cnt < self.need:
            return False
        p = np.roll(np.fft.fftshift(self._acc), FINE // 2).reshape(-1, FINE).mean(axis=1) / (self._cnt * BATCH)
        self._acc[:] = 0
        self._cnt = 0
        w = min(len(p) // 2 * 2 - 1, 2 * int(150e3 / self.width) + 1)
        floor = np.maximum(ndimage.percentile_filter(p, 40, size=w, mode="nearest"), 1e-20)
        self.excess = p / floor - 1.0
        self.floor_db = float(10 * np.log10(np.median(floor) / (self.ch.n * self.ch.fs)))
        return True

    def carriers(self, limit: float = 0.46) -> list[dict]:
        if self.excess is None:
            return []
        e, w = self.excess, self.width
        n, mid = len(e), len(e) // 2
        on = e > 10 ** (self.thr / 10) - 1
        on = ndimage.binary_closing(np.pad(on, 4), np.ones(4))[4:-4]                       # bridges the gaps between FSK tones
        lab, cnt = ndimage.label(on)
        out = []
        for sl, in ndimage.find_objects(lab, cnt):
            v = np.maximum(e[sl], 0.0)
            pk, tot = float(v.max()), float(v.sum())
            i = np.arange(sl.start, sl.stop)
            strong = v > pk / 100                              # skirts of a strong signal do not count for width and centre
            c = float((i[strong] * v[strong]).sum() / v[strong].sum())
            width = (np.flatnonzero(strong)[-1] - np.flatnonzero(strong)[0] + 1) * w
            if abs(c - mid) > limit * n or not 1.4e3 < width <= 32e3 or pk > 0.75 * tot:
                continue                                       # an unmodulated carrier has nearly everything in one bin
            out.append({"offset_hz": (c - mid) * w, "width_hz": width, "snr_db": 10 * np.log10(pk)})
        return [c for c in out if not any(abs(q["offset_hz"] - c["offset_hz"]) < 45e3 and q["snr_db"] > c["snr_db"] + 25 for q in out)]


def gfsk_phase(chips: np.ndarray, sps: float, dev: float, rate: float, bt: float | None, n: int | None = None) -> np.ndarray:
    """Phase (rad) of a (Gaussian filtered) FSK signal of +-1 ``chips``; edge chips are held outside."""
    n = round(len(chips) * sps) if n is None else n
    pad = int(np.ceil(2 * sps))
    k = np.clip(np.floor((np.arange(-pad, n + pad) + 0.5) / sps).astype(int), 0, len(chips) - 1)
    f = np.asarray(chips, dtype=np.float64)[k]
    if bt:
        f = ndimage.gaussian_filter1d(f, np.sqrt(np.log(2)) / (2 * np.pi * bt) * sps, mode="nearest", truncate=3.0)
    f = f[pad:pad + n]
    return 2 * np.pi * dev / rate * (np.cumsum(f) - 0.5 * f)


class Modem:
    """Burst receiver for one format.

    ``header`` is a chip string; a bit is ``cpb`` chips (2 = Manchester, 01 = 1, 10 = 0).  ``frame(bits)`` is called with the soft bits
    after the header (positive = 1) as soon as ``bits`` of them are available and returns either a longer length still needed (int) or
    the decoded frame / None.
    """

    def __init__(self, rate: float, baud: float, dev: float, header: str, bits: int, frame, cpb: int = 1, bt: float | None = 0.5,
                 side: int = 2, threshold: float = 0.55) -> None:
        self.rate, self.baud, self.dev, self.bits, self.frame, self.cpb = rate, baud, dev, bits, frame, cpb
        self.sps = rate / baud
        self.thr = threshold
        chips = np.array([1.0 if c == "1" else -1.0 for c in header])
        self.k = len(chips)
        hz = chips - chips.mean()
        self._h = hz / np.sqrt((hz ** 2).sum())
        self._off = np.round(np.arange(self.k) * self.sps).astype(int)
        self._ref = np.exp(-1j * gfsk_phase(chips, self.sps, dev, rate, bt)).astype(np.complex64)
        self._step = max(1, int(self.sps / 5))
        self._box = max(1, round(self.sps))
        self._nfft = 1 << (int(np.ceil(np.log2(len(self._ref)))) + 1)
        span = cpb + 2 * side                                  # templates of neighbours + bit + neighbours
        self._w = int(span * self.sps)
        self._side = side
        pat, ones = [], []
        for v in range(1 << (2 * side + 1)):
            b = [(v >> i) & 1 for i in range(2 * side + 1)]
            mid = [b[side]] if cpb == 1 else [1 - b[side], b[side]]
            pat.append(b[:side] + mid + b[side + 1:])
            ones.append(b[side])
        t = [np.exp(-1j * gfsk_phase(np.array(p) * 2.0 - 1, self.sps, dev, rate, bt, self._w)) for p in pat]
        order = np.argsort(np.array(ones), kind="stable")      # first half: bit 0, second half: bit 1
        self._t = np.array(t)[order].T.astype(np.complex64)
        self._half = len(pat) // 2
        self.polarity = 1                                      # of the frame being decoded (-1: spectrum inverted)
        self.reset()

    def reset(self) -> None:
        self._x = np.zeros(1, dtype=np.complex64)              # samples not finished with, and the smoothed discriminator of them
        self._d = np.zeros(0, dtype=np.float32)
        self._base = 0                                         # absolute index of _x[0]
        self._scan = 1                                         # next header position to test (absolute)
        self._pend = None                                      # header found, waiting for the rest of the frame

    def shift(self, hz: float) -> None:
        """The samples to come are taken from ``hz`` higher: turn the stored ones to match, so that no frame is lost."""
        self._x *= np.exp(-2j * np.pi * hz / self.rate * np.arange(len(self._x))).astype(np.complex64)
        self._d -= np.float32(2 * np.pi * hz / self.rate)
        if self._pend is not None:
            self._pend = (self._pend[0], self._pend[1] - hz, *self._pend[2:])

    # -------------------------------------------------------- header
    def _scores(self, a: int, e: int) -> tuple[np.ndarray, np.ndarray]:
        """Normalised correlation with the header for start positions a..e (relative to _x) every ``_step`` samples."""
        n = np.arange(a, e, self._step)
        cs = self._c
        acc = np.zeros(len(n), np.float32)
        s1, s2 = np.zeros(len(n), np.float32), np.zeros(len(n), np.float32)
        for h, o in zip(self._h.tolist(), self._off.tolist()):
            v = cs[a + o:e + o:self._step]
            acc += h * v
            s1 += v
            s2 += v * v
        return n, acc / np.sqrt(np.maximum(s2 - s1 * s1 / self.k, 1e-9))

    def push(self, x: np.ndarray) -> list[tuple]:
        """Feed samples; returns [(decoded frame, frequency offset Hz, level dB, absolute start sample)]."""
        self._x = np.concatenate((self._x, x))
        k = len(self._d) + 1
        lim = 3.5 * self.dev / self.rate * 2 * np.pi
        new = np.angle(self._x[k:] * np.conj(self._x[k - 1:-1])).astype(np.float32)
        self._d = np.concatenate((self._d, np.clip(new, -lim, lim)))
        cs = np.concatenate(([0.0], np.cumsum(self._d, dtype=np.float64)))
        self._c = ((cs[self._box:] - cs[:-self._box]) / self._box).astype(np.float32)      # _c[n]: mean of the chip that starts at x[n]
        out = []
        hdr = int(self.k * self.sps) + self._box + 2
        guard = int(self.k * self.sps)                         # look this far for a better match before accepting one
        while True:
            if self._pend is None:
                a, e = self._scan - self._base, len(self._x) - hdr - guard
                if e <= a:
                    break
                n, c = self._scores(a, e + guard)
                m = -(-(e - a) // self._step)                  # positions with enough samples after them to decide
                pol, c, g = np.where(c > 0, 1, -1), np.abs(c), guard // self._step
                hit = np.flatnonzero(c[:m] > self.thr)
                if not len(hit):
                    self._scan += m * self._step
                    break
                j = hit[0]
                while j < m and (k := j + int(np.argmax(c[j:j + g]))) != j:                # climb: a preamble resembles many headers
                    j = k
                if j >= m:
                    self._scan = self._base + int(n[hit[0]])
                    if len(self._x) > 6 * guard + hdr:         # endless false preamble
                        self._scan += guard
                        continue
                    break
                self._pend = (*self._refine(int(n[j]), pol[j]), self.bits)
            pos, f, sign, bits = self._pend
            need = pos - self._base + (self.k + (bits + 1) * self.cpb + self._side) * self.sps * 1.003 + self.sps
            if need >= len(self._x):
                break
            self.polarity = sign
            soft, end = self._bits(pos - self._base + self.k * self.sps, f, sign, bits)
            r = self.frame(soft)
            if isinstance(r, int):
                self._pend = (pos, f, sign, r)
                continue
            self._pend = None
            if r is None:
                self._scan = int(pos + self.k * self.sps / 2)
            else:
                a, e = int(pos - self._base), int(end)
                lvl = 10 * np.log10(float(np.mean(np.abs(self._x[a:e]) ** 2)) + 1e-20)
                out.append((r, f, lvl, int(pos)))
                self._scan = int(self._base + end - 3 * self.sps)
        cut = min(self._scan if self._pend is None else int(self._pend[0]), self._base + len(self._x)) - self._base - int(4 * self.sps)
        if cut > 0:
            self._x, self._d, self._base = self._x[cut:], self._d[cut:], self._base + cut
        return out

    def _refine(self, n: int, pol: int) -> tuple[float, float, int]:
        """Best start sample (absolute, fractional) and frequency offset near ``n``."""
        ref = self._ref if pol > 0 else np.conj(self._ref)
        r = 2 * self._step
        d = np.arange(max(-r, -n), min(r + 1, len(self._x) - len(ref) - n))
        seg = self._x[(n + d)[:, None] + np.arange(len(ref))] * ref
        m = np.abs(sfft.fft(seg, self._nfft, axis=1))
        i, j = np.unravel_index(int(np.argmax(m)), m.shape)
        q = m[i, [j - 1, j, (j + 1) % self._nfft]]
        f = j + _vertex(q)
        t = _vertex(m[[i - 1, i, i + 1], j]) if 0 < i < len(d) - 1 else 0.0
        f = (f + self._nfft / 2) % self._nfft - self._nfft / 2
        return float(self._base + n + d[i] + t), float(f * self.rate / self._nfft), pol

    def _bits(self, start: float, f: float, pol: int, count: int) -> tuple[np.ndarray, float]:
        """Soft bits of a frame whose first chip starts at x[start] and the position after the last one."""
        block, lead = 32 // self.cpb, self._side * self.sps
        a = max(0, int(start - lead - 2 * self.sps))
        x = self._x[a:]
        x = x[:int((count * self.cpb + 2 * self._side + 4) * self.sps * 1.003 + 2 * self.sps) + 2]
        x = x * np.exp(-2j * np.pi * f / self.rate * np.arange(len(x))).astype(np.complex64)
        if pol < 0:
            x = np.conj(x)
        t, per = start - a - lead, self.sps * self.cpb
        el = max(1.0, self.sps / 6)
        w = np.arange(self._w)
        out = np.zeros(count, np.float32)
        for i in range(0, count, block):
            nb = min(block, count - i)
            p = t + per * np.arange(nb)
            m = []
            for o in (0.0, -el, el):
                ix = np.clip(np.floor(p + o + 0.5).astype(int), 0, max(0, len(x) - self._w))
                v = np.abs(x[ix[:, None] + w] @ self._t)
                m.append(v[:, self._half:].max(axis=1) - v[:, :self._half].max(axis=1))
            out[i:i + nb] = m[0]
            s0, sm, sp = (float(np.abs(v).sum()) for v in m)
            e = _vertex((sm, s0, sp)) * el * nb / block
            per += 0.08 * e / block                            # second-order loop: position and symbol period
            t += per * nb + 0.5 * e
        return out / (float(np.mean(np.abs(out))) + 1e-12), a + t + lead


def _vertex(q) -> float:
    """Offset (-0.5..0.5) of the maximum of a parabola through three equidistant values."""
    d = 2 * q[1] - q[0] - q[2]
    return float(np.clip(0.5 * (q[2] - q[0]) / d, -0.5, 0.5)) if d > 0 else 0.0
