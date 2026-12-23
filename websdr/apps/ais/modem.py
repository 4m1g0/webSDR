"""AIS modem (ITU-R M.1371): GMSK 9600 bit/s, NRZI, HDLC framing, for the two channels of the marine VHF band at once.

``AisReceiver.process(iq)`` works on a fixed grid of internal blocks whatever the size of the calls, so the result only depends on
the samples.  Chain: mix to 162 MHz (only when tuned elsewhere), decimate to ~128 kS/s, and for each channel mix + resample to
48 kS/s (5 samples per symbol).  Bursts are found by correlating the one-symbol differential signal with the end of the training
sequence and the start flag: a carrier offset only turns the correlation, so it needs no frequency search and measures it.
Each candidate gets a coherent demodulation: matched filter (first Laurent pulse), timing and frequency from the squared symbols,
phase tracking; and, if that fails the CRC (bad modulators, phase jumps), a one-symbol differential decision on the same samples.
"""
from __future__ import annotations

import binascii
import collections
import math
from fractions import Fraction

import numpy as np
from scipy import fft, ndimage, signal

from ...dsp import FirDecimator
from ..fm.dsp import Resampler, lowpass_taps

BAUD = 9600
SPS = 5
RATE = BAUD * SPS
CHANNELS = {"A": 161.975e6, "B": 162.025e6}
MID_HZ = 162.0e6
HALF_SPAN = 40e3                        # both channels, their sidebands and the frequency error, around MID_HZ
BT = 0.4
FLAG = "01111110"
SYNC_BITS = "01" * 8 + FLAG             # what the detector looks for: last 16 bits of the training sequence + start flag
SPAN = 24 + 1200                        # symbols: longest message (5 slots)
LENGTHS = (24 + 240, 24 + 500, SPAN)    # tries: one slot, two slots, everything
EDGE = 3 * SPS                          # samples around a burst for the filters
DETECT = 0.48                           # correlation threshold (0..1)
MIN_LINE = 0.18                         # strength of the line of the squared symbols: 0.4 for a clean burst
MIN_QUALITY = 0.45                      # part of the power that the decoded message explains
MIN_LEN, MAX_LEN = 40, 1064             # message bits, without CRC


# ------------------------------------------------------------------ bits

def fcs(tx: bytes) -> int:
    """HDLC CRC-16 (X.25) of bytes given in transmission order, first bit = MSB; sent MSB first after the data."""
    return binascii.crc_hqx(tx, 0xFFFF) ^ 0xFFFF


def _swap(data: bytes) -> bytes:
    """Reverse the bits of every byte: HDLC sends each byte least significant bit first."""
    return np.packbits(np.unpackbits(np.frombuffer(data, np.uint8)), bitorder="little").tobytes()


def stuff(bits: str) -> str:
    return bits.replace("11111", "111110")


def destuff(bits: str) -> str:
    return bits.replace("111110", "11111")


def frame_bits(payload: str) -> str:
    """Message bits (a multiple of 8, as '0'/'1' text) -> the bits on the air: training, flag, stuffed data + CRC, flag."""
    if len(payload) % 8:
        raise ValueError("the payload must be whole bytes")
    tx = _swap(int(payload, 2).to_bytes(len(payload) // 8, "big"))
    tx += fcs(tx).to_bytes(2, "big")
    return "01" * 12 + FLAG + stuff(f"{int.from_bytes(tx, 'big'):0{len(tx) * 8}b}") + FLAG


def deframe(bits: str) -> tuple[str | None, bool]:
    """Bits after the start flag -> (message bits or None, whether an end flag was found).  The last bit of the end flag is not
    looked at: it is the last one of the transmission and the carrier may already be falling."""
    end = bits.find("111111") - 1
    if end < 0:
        return None, False
    raw = destuff(bits[:end])
    n = len(raw)
    if n % 8 or not MIN_LEN <= n - 16 <= MAX_LEN:
        return None, True
    tx = int(raw, 2).to_bytes(n // 8, "big")
    if fcs(tx[:-2]) != int.from_bytes(tx[-2:], "big"):
        return None, True
    msg = _swap(tx[:-2])
    return f"{int.from_bytes(msg, 'big'):0{n - 16}b}", True


# ------------------------------------------------------------------ waveforms

def nrzi_levels(bits: str, first: int = 1) -> np.ndarray:
    """NRZI: a 0 changes the level, a 1 keeps it.  -> array of +-1."""
    zeros = np.frombuffer(bits.encode(), np.uint8) == ord("0")
    return first * (1 - 2 * (np.cumsum(zeros) % 2)).astype(np.float64)


def _gauss(sps: int) -> np.ndarray:
    t = np.arange(-2 * sps, 2 * sps + 1) / sps
    g = np.exp(-2 * (math.pi * BT * t) ** 2 / math.log(2))
    return g / g.sum()


def gmsk_phase(levels: np.ndarray, sps: int = SPS) -> np.ndarray:
    """Phase (rad) at sps samples per symbol; symbol k takes the samples [k*sps, (k+1)*sps)."""
    f = np.convolve(np.pad(np.repeat(levels, sps), 2 * sps, mode="edge"), _gauss(sps), "valid")
    return np.cumsum(f) * (math.pi / 2 / sps)


def _laurent_pulse(sps: int, span: int = 4) -> np.ndarray:
    """Main pulse of the Laurent (PAM) decomposition of GMSK (sps and span even), odd length, unit energy."""
    lead = (span - 1) * sps // 2
    f = np.zeros(span * sps)
    f[lead:lead + sps] = 1.0
    f = np.convolve(np.pad(f, 2 * sps), _gauss(sps), "valid")
    q = np.concatenate(([0.0], np.cumsum(f))) * (math.pi / 2 / f.sum())
    s0 = np.sin(np.concatenate((q, math.pi / 2 - q[1:])))
    n = (span + 1) * sps
    c = np.prod([np.pad(s0, (0, span * sps))[i * sps:i * sps + n + 1] for i in range(span)], axis=0)
    return c / math.sqrt((c ** 2).sum())


# ------------------------------------------------------------------ one channel at 48 kS/s

class ChannelDecoder:
    """Finds and decodes the bursts of a 48 kS/s channel.  Same block sizes on every call -> same results."""

    def __init__(self) -> None:
        s = np.exp(1j * gmsk_phase(nrzi_levels("0" + SYNC_BITS)))
        d = s[SPS:] * s[:-SPS].conj()                                  # symbol 0 of SYNC_BITS starts at d[0]
        self._n = len(d)
        self._tmpl = np.stack((d, d.conj())).astype(np.complex64)      # the two polarities of the NRZI signal
        self._spec: dict[int, np.ndarray] = {}                         # FFT size -> spectrum of the correlators
        self._norm = float((np.abs(d) ** 2).sum())
        pulse = _laurent_pulse(2 * SPS)                                # at twice the sample rate
        j = np.arange(-SPS, SPS + 1) + len(pulse) // 2 - 2 * np.arange(-EDGE, EDGE + 1)[:, None]
        self._mf = np.where((j >= 0) & (j < len(pulse)), pulse[np.clip(j, 0, len(pulse) - 1)], 0).astype(np.complex64)
        self._rot = ((-1j) ** (np.arange(SPAN + 1) % 4)).astype(np.complex64)
        self._smooth, self._long, self._short = (w / w.sum() for w in (np.hanning(n + 2)[1:-1] for n in (27, 24 * SPS + 1, 7)))
        self._guard = 8                                                # samples around a local maximum
        self._pre = SPS + self._guard + 4 * SPS
        self.buf = np.zeros(self._pre, np.complex64)
        self.t0 = -self._pre                                           # index of buf[0] in the channel stream
        self._skip = 0                                                 # samples already used by a decoded burst
        self.candidates = self.bad_crc = 0
        self._power: collections.deque = collections.deque(maxlen=500)      # of the last pieces of 10 ms: the quiet ones are the noise

    def process(self, x: np.ndarray) -> list[dict]:
        self.buf = buf = np.concatenate((self.buf, x))
        k = max(1, len(x) // (RATE // 100))
        self._power.extend(np.mean(np.abs(x[:len(x) // k * k].reshape(k, -1)) ** 2, axis=1).tolist())
        first = self._pre                                              # candidates: first <= i < last
        last = len(buf) - SPAN * SPS - 6 * SPS
        if last <= first:
            return []
        out = []
        skip = self._skip
        failed = []
        done = []                                                      # (from, to, minimum correlation to look there again)
        for rho, i, f0 in sorted(self._detect(buf, first, last), reverse=True):
            if self.t0 + i < skip or any(lo < i < hi and rho < r for lo, hi, r in done):
                continue
            self.candidates += 1
            m = self._decode(buf, i, f0, rho)
            if m is None:
                done.append((i - 24 * SPS, i + 24 * SPS, rho - 0.1))
                if rho > 0.75:
                    failed.append(i)
            else:
                end = i + m.pop("symbols") * SPS
                done.append((i - 24 * SPS, end, 2.0))
                m["corr"] = round(rho, 2)
                m["at"] = self.t0 + i
                noise = float(np.percentile(self._power, 20)) + 1e-15
                m["snr_db"] = round(10 * math.log10(max(m["power"] / noise - 1, 0.01)), 1)      # in the ~20 kHz of the channel filter
                m["level_db"] = round(10 * math.log10(m.pop("power") + 1e-15), 1)
                out.append(m)
                self._skip = max(self._skip, self.t0 + end)
        self.bad_crc += sum(not any(lo < i < hi for lo, hi, r in done if r > 1) for i in failed)
        out.sort(key=lambda m: m["at"])
        cut = last - self._pre
        self.buf = buf[cut:]
        self.t0 += cut
        return out

    def _detect(self, buf, first, last):
        g = self._guard
        a, b = first - g, last + g                                     # template starts to evaluate
        x = buf[a - SPS:b + self._n - 1]
        d = x[SPS:] * x[:-SPS].conj()
        nf = fft.next_fast_len(len(d))                                 # circular correlation: the first b - a values are clean
        h = self._spec.get(nf)
        if h is None:
            h = self._spec[nf] = fft.fft(self._tmpl, nf, axis=1).conj()
        up, dn = fft.ifft(fft.fft(d, nf) * h, axis=1)[:, :b - a]
        e = np.concatenate(([0.0], np.cumsum(d.real.astype(np.float64) ** 2 + d.imag.astype(np.float64) ** 2)))
        e = e[self._n:] - e[:-self._n]
        pu, pd = np.abs(up), np.abs(dn)
        rho = np.maximum(pu, pd) / np.sqrt(np.maximum(e, 0.0) * self._norm + 1e-30)
        top = (rho >= DETECT) & (rho == ndimage.maximum_filter1d(rho, 2 * g + 1))
        for k in np.flatnonzero(top[g:len(rho) - g]) + g:
            v = up[k] if pu[k] >= pd[k] else dn[k]
            yield float(rho[k]), a + int(k), float(np.angle(v)) / SPS

    @staticmethod
    def _cut(buf, i, nsym, f):
        """nsym symbols from sample i on (and EDGE around them), the frequency offset f (rad / sample) removed."""
        seg = buf[i - EDGE:i + nsym * SPS + EDGE + 1]
        return seg * np.exp(-1j * f * np.arange(len(seg))).astype(np.complex64)

    def _symbols(self, seg, nsym, rows=slice(None)):
        """Matched-filter output at the symbol instants, one column per timing hypothesis (steps of 0.1 symbol)."""
        win = np.lib.stride_tricks.sliding_window_view(seg, 2 * EDGE + 1)[SPS::SPS][:nsym]
        return (win @ self._mf[:, rows]) * self._rot[:nsym, None]

    def _decode(self, buf, i, f0, rho):
        # timing and residual frequency: the strongest line of the squared symbols (GMSK ~ BPSK after the pi/2 derotation)
        n = 128
        rows = self._symbols(self._cut(buf, i, n, f0), n).T
        nfft, lim = 512, 80                                            # +-750 Hz
        steps = (0, 1)
        sp = np.abs(np.fft.fft(rows ** 2, nfft, axis=1))
        sp = np.concatenate((sp[:, -lim:], sp[:, :lim + 1]), axis=1)
        row, k = np.unravel_index(int(sp.argmax()), sp.shape)
        if sp[row, k] < MIN_LINE * float((np.abs(rows[row]) ** 2).sum()):
            if rho < 0.6:
                return None                                            # noise
            steps, row, k = (1,), SPS, lim                             # clear start of a burst but no stable phase
        w = 2 * math.pi * (int(k) - lim) / nfft / 2                    # rad / symbol
        for n in LENGTHS:
            seg = self._cut(buf, i, n, f0 + w / SPS)
            flag = False
            for attempt in steps:
                if attempt == 0:                                       # coherent
                    z = self._symbols(seg, n, [row])[:, 0]
                    z = z * np.exp(-0.5j * np.unwrap(np.angle(np.convolve(z * z, self._smooth, "same"))))
                    a = z.real[1:] * z.real[:-1] > 0                   # a[k]: level (+-) of symbol k + 1
                else:                                                  # no phase reference: one-symbol differential
                    y = np.convolve(seg, self._short, "same")
                    y = y[EDGE + (row - SPS) // 2 + SPS * np.arange(1, n + 1)]
                    a = (y[1:] * y[:-1].conj()).imag > 0
                bits = ((a[1:] == a[:-1]).astype(np.uint8) + 48).tobytes().decode()     # bits[k]: bit k + 2 of SYNC_BITS
                p = bits.find(FLAG, 9, 27)
                payload, found = deframe(bits[(p if p >= 0 else 14) + 8:])
                flag |= found
                if payload is None:
                    continue
                used = min(n, 38 + len(payload))
                q, power = self._quality(seg, a, row, used)
                if q < MIN_QUALITY:
                    continue
                return {"bits": payload, "symbols": used, "freq_hz": round((f0 * SPS + w) * BAUD / (2 * math.pi)), "power": power,
                        "coherent": attempt == 0}
            if flag:
                break
        return None

    def _quality(self, seg, a, row, used):
        """Compare the burst with the signal that the decisions stand for: (part of the power it explains, mean power)."""
        ref = np.exp(1j * gmsk_phase(np.concatenate(([1.0], 2.0 * a[:used - 1] - 1.0))))
        at = EDGE + (row - SPS) // 2
        y = seg[at:at + len(ref)]
        c = np.convolve(y * ref.conj(), self._long, "same")[8 * SPS:]
        p = float(np.mean(np.abs(y[8 * SPS:]) ** 2))
        return min(1.0, float(np.mean(np.abs(c) ** 2)) / (p + 1e-30)), p


# ------------------------------------------------------------------ wideband receiver

class _Resampler:
    """Complex x up / down with one ``FirDecimator`` per output phase: the same as ``fm.dsp.Resampler``, several times faster.
    Every call must bring a multiple of ``down`` samples."""

    def __init__(self, taps, up: int, down: int) -> None:
        self.up, self.down = up, down
        self._phases = [(p * down // up, FirDecimator(taps[p * down % up::up] * up, down)) for p in range(up)]
        self._hist = np.zeros(-(-len(taps) // up), np.complex64)

    def process(self, x: np.ndarray) -> np.ndarray:
        h, n = len(self._hist), len(x) // self.down
        buf = np.concatenate((self._hist, x))
        self._hist = buf[len(buf) - h:]
        return np.stack([fir.run(buf, h + at, n) for at, fir in self._phases], axis=1).ravel()


class AisReceiver:
    """Both channels from one IQ stream.  ``out_of_span``: the capture does not contain them, ``process`` does nothing."""

    def __init__(self, center_hz: float, fs: float) -> None:
        self.fs = fs = int(fs)
        self.shift = MID_HZ - float(center_hz)
        self.out_of_span = abs(self.shift) + HALF_SPAN > fs / 2 * 0.95
        self.dec: dict[str, ChannelDecoder] = {}
        if self.out_of_span:
            return
        d1 = max(1, int(fs // 120000))
        r1 = Fraction(fs, d1)
        ratio = RATE / r1
        if ratio.numerator > 200:
            raise ValueError("unsupported sample rate")
        up, down = ratio.numerator, ratio.denominator
        r1 = float(r1)
        self._first = Resampler(lowpass_taps(fs, HALF_SPAN, r1 - HALF_SPAN), 1, d1) if d1 > 1 else None
        unit = d1 * down
        self.block = unit * max(1, round(fs / 20 / unit))              # ~50 ms, whole output samples
        n1 = self.block // d1
        taps = lowpass_taps(r1 * up, 7800.0, 15000.0)
        self._tune = {}
        for name, f in CHANNELS.items():
            w = -2 * math.pi * (f - MID_HZ) / r1
            self._tune[name] = [np.exp(1j * w * np.arange(n1)).astype(np.complex64), w * n1, 0.0, _Resampler(taps, up, down)]
            self.dec[name] = ChannelDecoder()
        self._mix = None
        if abs(self.shift) > 1.0:
            w = -2 * math.pi * self.shift / fs
            self._mix = [np.exp(1j * w * np.arange(self.block)).astype(np.complex64), w * self.block, 0.0]
        self._buf: list[np.ndarray] = []
        self._have = 0

    def process(self, iq: np.ndarray) -> list[dict]:
        """-> [{"ch", "bits", "freq_hz", "level_db" (dBFS), "snr_db", ...}] of the messages with a good CRC."""
        if self.out_of_span:
            return []
        self._buf.append(iq)
        self._have += len(iq)
        if self._have < self.block:
            return []
        x = np.concatenate(self._buf)
        out = []
        n = len(x) // self.block * self.block
        for i in range(0, n, self.block):
            out += self._block(x[i:i + self.block])
        self._buf, self._have = [x[n:].copy()], len(x) - n
        return out

    @staticmethod
    def _spin(x, osc):
        y = x * osc[0] * np.complex64(np.exp(1j * osc[2]))
        osc[2] = math.remainder(osc[2] + osc[1], 2 * math.pi)
        return y

    def _block(self, x):
        if self._mix is not None:
            x = self._spin(x, self._mix)
        if self._first is not None:
            x = self._first.process(x)
        out = []
        for name, osc in self._tune.items():
            for m in self.dec[name].process(osc[3].process(self._spin(x, osc))):
                out.append({"ch": name, **m})
        return out

    @property
    def bad_crc(self) -> int:
        return sum(d.bad_crc for d in self.dec.values())
