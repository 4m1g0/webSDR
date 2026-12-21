"""RDS signal generator for the demo device and the tests.

``rds_baseband(idx, fs, ...)`` is a *pure function of the sample index*: the group sequence is a deterministic function of the
group number, so any chunking of the sample stream renders the same samples.  Output is the 57 kHz DSB-SC BPSK subcarrier in
units of full FM deviation (1.0 = 75 kHz); the usual 2 kHz injection is ``amplitude=0.027``.

Group schedule (11.4 groups/s): groups with ``g % 8 in (0, 2, 4, 6)`` are 0A (PS + AF), ``(1, 3, 5)`` are 2A (RadioText) and
``g % ct_every == 7`` replaces the slot by a 4A (clock).  The RadioText message rotates every ``rt_period_s`` seconds
(A/B flag toggles).  Data is differentially encoded; the encoder parity of all previous groups is cached, so the first call at a
large group number costs time proportional to that number.

The shaped biphase waveform uses a ``sin^2`` pulse of one bit length for every half-bit symbol (Nyquist at the half-bit
instants, like the standard's raised-cosine biphase), at ``amplitude`` peak.
"""
from __future__ import annotations

import datetime as _dt
import functools

import numpy as np

from .rds import BIT_RATE, RDS_CHARSET, SUBCARRIER_HZ, encode_block

GROUP_BITS = 104


def _char_code(ch: str) -> int:
    try:
        return RDS_CHARSET.index(ch)
    except ValueError:
        return 0x20


def _text_codes(text: str, n: int) -> list[int]:
    return [_char_code(c) for c in text[:n].ljust(n)]


def _clock_words(when: _dt.datetime) -> tuple[int, int, int]:
    """(B low 2 bits + C, D) data words of a 4A group for an aware datetime."""
    off = when.utcoffset() or _dt.timedelta(0)
    half_hours = int(off.total_seconds() // 1800)
    utc = when.astimezone(_dt.timezone.utc)
    mjd = (utc.date() - _dt.date(1858, 11, 17)).days
    b_low = (mjd >> 15) & 3
    c = ((mjd & 0x7FFF) << 1) | (utc.hour >> 4 & 1)
    d = ((utc.hour & 0xF) << 12) | (utc.minute << 6) | (0x20 if half_hours < 0 else 0) | (abs(half_hours) & 0x1F)
    return b_low, c, d


class RdsStream:
    """Deterministic RDS bit / sample source."""

    def __init__(self, *, pi: int, ps: str, rt, pty: int = 0, tp: bool = False, ta: bool = False, ms: bool = True,
                 af=(), clock: _dt.datetime | None = None, rt_period_s: float = 20.0, ct_every: int = 55,
                 amplitude: float = 0.027, carrier_hz: float = SUBCARRIER_HZ, carrier_phase: float = 0.0):
        self.pi, self.pty, self.tp, self.ta, self.ms = int(pi) & 0xFFFF, int(pty) & 31, bool(tp), bool(ta), bool(ms)
        self.ps = ps.ljust(8)[:8]
        self.rt = [rt] if isinstance(rt, str) else list(rt)
        self.af = [round(float(f), 1) for f in af]
        self.clock = clock
        self.rt_groups = max(8, int(round(rt_period_s * BIT_RATE / GROUP_BITS)))
        self.ct_every = max(8, int(ct_every))
        self.amplitude, self.carrier_hz, self.carrier_phase = float(amplitude), float(carrier_hz), float(carrier_phase)
        self._parity = [0]                       # parity of all encoded data bits before group g
        self._groups: dict[int, np.ndarray] = {}
        self._af_pairs = self._build_af()

    # -------------------------------------------------------------- groups
    def _build_af(self) -> list[int]:
        if not self.af:
            return [0xCDCD]                     # "filler, filler"
        codes = [224 + len(self.af)] + [int(round((f - 87.5) * 10)) for f in self.af]
        if len(codes) % 2:
            codes.append(205)
        return [(codes[i] << 8) | codes[i + 1] for i in range(0, len(codes), 2)]

    def group_words(self, g: int) -> list[tuple[int, str]]:
        """Four (16-bit data, offset name) blocks of group ``g``."""
        base = (self.pi, "A")
        tp_pty = (int(self.tp) << 10) | (self.pty << 5)
        slot = g % 8
        if self.clock is not None and g % self.ct_every == 7:
            when = self.clock + _dt.timedelta(seconds=g * GROUP_BITS / BIT_RATE)
            b_low, c, d = _clock_words(when.replace(second=0, microsecond=0))
            return [base, ((4 << 12) | tp_pty | b_low, "B"), (c, "C"), (d, "D")]
        if slot % 2 == 0:
            k = g // 2                                           # 0A groups are the even groups
            seg = k % 4
            n_af = k // 4
            b = tp_pty | (int(self.ta) << 4) | (int(self.ms) << 3) | seg
            c = self._af_pairs[n_af % len(self._af_pairs)]
            codes = _text_codes(self.ps, 8)
            return [base, (b, "B"), (c, "C"), ((codes[2 * seg] << 8) | codes[2 * seg + 1], "D")]
        msg_no = g // self.rt_groups
        text = self.rt[msg_no % len(self.rt)]
        nseg = 16
        if len(text) < 64:
            text = text + "\r"
            nseg = (len(text) + 3) // 4
        codes = _text_codes(text, 64)
        seg = (g // 2) % nseg
        b = (2 << 12) | tp_pty | ((msg_no & 1) << 4) | seg
        c = (codes[4 * seg] << 8) | codes[4 * seg + 1]
        d = (codes[4 * seg + 2] << 8) | codes[4 * seg + 3]
        return [base, (b, "B"), (c, "C"), (d, "D")]

    def group_bits(self, g: int) -> np.ndarray:
        """The 104 *data* (pre differential encoding) bits of group g."""
        bits = self._groups.get(g)
        if bits is None:
            word = 0
            for data, off in self.group_words(g):
                word = (word << 26) | encode_block(data, off)
            bits = np.array([(word >> (GROUP_BITS - 1 - i)) & 1 for i in range(GROUP_BITS)], dtype=np.uint8)
            if len(self._groups) > 512:
                self._groups.clear()
            self._groups[g] = bits
        return bits

    def _parity_before(self, g: int) -> int:
        while len(self._parity) <= g:
            self._parity.append(self._parity[-1] ^ int(self.group_bits(len(self._parity) - 1).sum() & 1))
        return self._parity[g]

    def data_bits(self, n0: int, n1: int) -> np.ndarray:
        """Data bits n0..n1-1 (bit stream index), before differential encoding."""
        g0, g1 = n0 // GROUP_BITS, (n1 - 1) // GROUP_BITS
        allb = np.concatenate([self.group_bits(g) for g in range(g0, g1 + 1)])
        return allb[n0 - g0 * GROUP_BITS: n1 - g0 * GROUP_BITS]

    def encoded_bits(self, n0: int, n1: int) -> np.ndarray:
        """Differentially encoded bits n0..n1-1 (what is sent over the air)."""
        g0 = n0 // GROUP_BITS
        first = g0 * GROUP_BITS
        d = self.data_bits(first, n1)
        enc = np.bitwise_xor.accumulate(d) ^ np.uint8(self._parity_before(g0))
        return enc[n0 - first:]

    # -------------------------------------------------------------- waveform
    def baseband(self, idx, fs: float) -> np.ndarray:
        idx = np.asarray(idx, dtype=np.int64)
        t_bits = idx * (BIT_RATE / fs)                         # position in bits
        ksym = np.floor(t_bits * 2.0).astype(np.int64)         # half-bit symbol whose pulse started last
        n0, n1 = int(ksym.min()) // 2 - 1, int(ksym.max()) // 2 + 1
        n0 = max(n0, 0)
        enc = self.encoded_bits(n0, max(n1, n0) + 1).astype(np.float64) * 2.0 - 1.0

        def sym(k):                                            # half-bit symbol values c_k = d_b * (+1 even, -1 odd)
            b = np.clip(k // 2 - n0, 0, len(enc) - 1)
            return enc[b] * np.where(k % 2 == 0, 1.0, -1.0) * (k >= 0)

        def pulse(tau):                                        # sin^2 of one bit length (tau in bits)
            return np.where((tau >= 0) & (tau < 1.0), np.sin(np.pi * tau) ** 2, 0.0)

        s = sym(ksym) * pulse(t_bits - ksym * 0.5) + sym(ksym - 1) * pulse(t_bits - (ksym - 1) * 0.5)
        cyc = np.mod(self.carrier_hz * idx, fs) / fs
        carrier = np.cos(2.0 * np.pi * cyc + self.carrier_phase)
        return (self.amplitude * s * carrier).astype(np.float32)


def rds_baseband(idx, fs: float, *, pi: int, ps: str, rt, pty: int = 0, tp: bool = False, ta: bool = False,
                 ms: bool = True, af=(), clock: _dt.datetime | None = None, rt_period_s: float = 20.0,
                 ct_every: int = 55, amplitude: float = 0.027, carrier_hz: float = SUBCARRIER_HZ,
                 carrier_phase: float = 0.0) -> np.ndarray:
    """RDS subcarrier for the given sample indices (float32, units of full deviation)."""
    return _stream(pi, ps, tuple([rt] if isinstance(rt, str) else rt), pty, tp, ta, ms, tuple(af), clock,
                   rt_period_s, ct_every, amplitude, carrier_hz, carrier_phase).baseband(idx, fs)


@functools.lru_cache(maxsize=32)
def _stream(pi, ps, rt, pty, tp, ta, ms, af, clock, rt_period_s, ct_every, amplitude, carrier_hz, carrier_phase):
    return RdsStream(pi=pi, ps=ps, rt=rt, pty=pty, tp=tp, ta=ta, ms=ms, af=af, clock=clock, rt_period_s=rt_period_s,
                     ct_every=ct_every, amplitude=amplitude, carrier_hz=carrier_hz, carrier_phase=carrier_phase)


def make_station(**kw):
    """``extra_mpx`` callable ``fn(idx, fs)`` for a SyntheticDevice station."""
    stream = RdsStream(**kw)
    return lambda idx, fs: stream.baseband(idx, fs)
