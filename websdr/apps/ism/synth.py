"""Encoders (sensor frames -> pulse/gap lists), IQ modulators and the deterministic demo traffic of the 433 MHz app.

The encoders are the inverse of the decoders in decoders.py and were written from the same rtl_433 sources; they are the
only validation available without hardware.  Everything the demo renders is a pure function of the sample index.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

from .pulses import (BIG_GAP_US, PulseTrain, bytes_bits, crc8, int_bits, parity8, reflect4, reflect8, xor_bytes)

# ------------------------------------------------------------------------------------------------ pulse builders


def ppm_pairs(bits, pulse=500.0, short=1000.0, long=2000.0, sync_gap=4000.0, repeats=1, lead_sync=False):
    """Each bit is carried by the gap after its pulse; every frame ends with a terminator pulse followed by the sync gap."""
    pairs = []
    if lead_sync:
        pairs.append((pulse, sync_gap))
    for _ in range(repeats):
        for b in bits:
            pairs.append((pulse, long if b else short))
        pairs.append((pulse, sync_gap))
    return pairs


def pwm_pairs(bits, short, long, gap, repeats=1, frame_gap=None, trailer=None):
    """Short pulse = 1, long pulse = 0, fixed gap; `trailer` is an extra pulse (EV1527 sync) appended after each frame."""
    pairs = []
    for r in range(repeats):
        for b in bits:
            pairs.append((short if b else long, gap))
        if trailer is not None:
            pairs.append(trailer)
        elif frame_gap and pairs:
            pairs[-1] = (pairs[-1][0], frame_gap)
    return pairs


def edges_to_pairs(edges):
    """Alternating edge times (us, first = rising) -> (pulse, gap) pairs."""
    pairs = []
    for i in range(0, len(edges) - 1, 2):
        nxt = edges[i + 2] if i + 2 < len(edges) else None
        pairs.append((edges[i + 1] - edges[i], (nxt - edges[i + 1]) if nxt is not None else BIG_GAP_US))
    return pairs


def manchester_zerobit_pairs(raw, short=488.0):
    """Waveform whose rtl_433 zero-bit slicing yields `raw` (raw[0] is the implicit first rising edge and must be 0)."""
    assert raw[0] == 0
    t = 0.0
    edges = [0.0]
    lvl = 1
    for bit in raw[1:]:
        need = 1 if bit == 1 else 0          # bit 1 = falling data edge (level must be high), bit 0 = rising (low)
        if lvl != need:
            edges.append(t + short)
            lvl = need
        t += 2 * short
        edges.append(t)
        lvl ^= 1
    if lvl == 1:
        edges.append(t + short)
    return edges_to_pairs(edges)


def dmc_pairs(raw, short=520.0, long=1040.0, tail_gap=5000.0):
    syms = []
    for b in raw:
        syms += [short, short] if b else [long]
    if len(syms) % 2:
        syms.append(tail_gap)
    else:
        syms[-1] = max(syms[-1], tail_gap)
    return [(syms[i], syms[i + 1]) for i in range(0, len(syms), 2)]


def nrz_pairs(bits, bit_us=58.0):
    """NRZ bits -> (mark, space) pairs; leading zeros are returned separately as the pre-gap in us."""
    runs = []
    for b in bits:
        if runs and runs[-1][0] == b:
            runs[-1][1] += 1
        else:
            runs.append([b, 1])
    pre = 0.0
    if runs and runs[0][0] == 0:
        pre = runs[0][1] * bit_us
        runs = runs[1:]
    pairs = []
    for i in range(0, len(runs), 2):
        mark = runs[i][1] * bit_us
        space = runs[i + 1][1] * bit_us if i + 1 < len(runs) else BIG_GAP_US
        pairs.append((mark, space))
    return pairs, pre


# ------------------------------------------------------------------------------------------------ sensor encoders

def nexus(id_, channel, temp_c, hum, battery_ok=True, test=False, repeats=12):
    t12 = int(round(temp_c * 10)) & 0xFFF
    ch = channel - 1
    bits = (int_bits(id_, 8) + [int(battery_ok), int(test), (ch >> 1) & 1, ch & 1] + int_bits(t12, 12) + [1, 1, 1, 1]
            + int_bits(hum, 8))
    assert len(bits) == 36
    return ppm_pairs(bits, 500, 1000, 2000, 4000, repeats)


def prologue(id_, channel, temp_c, hum, battery_ok=True, button=False, repeats=7):
    t12 = int(round(temp_c * 10)) & 0xFFF
    bits = (int_bits(9, 4) + int_bits(id_, 8) + [int(battery_ok), int(button)] + int_bits(channel - 1, 2) + int_bits(t12, 12)
            + int_bits(hum, 8))
    assert len(bits) == 36
    return ppm_pairs(bits, 500, 2000, 4000, 9000, repeats, lead_sync=True)


def acurite609(id_, temp_c, hum, battery_ok=True, repeats=3):
    t12 = int(round(temp_c * 10)) & 0xFFF
    status = 0x2 if battery_ok else 0xA
    b = [id_ & 0xFF, (status << 4) | (t12 >> 8), t12 & 0xFF, hum & 0xFF]
    b.append(sum(b) & 0xFF)
    return ppm_pairs(bytes_bits(b), 500, 1000, 2000, 5000, repeats)


def lacrosse_tx(id_, kind, value, repeats=2, frame_gap=29000.0):
    """kind 'temp' (deg C) or 'hum' (% RH)."""
    v = int(round((value + 50.0) * 10)) if kind == "temp" else int(round(value * 10))
    n5, n6, n7 = v // 100, (v // 10) % 10, v % 10
    n = [0, 0xA, 0 if kind == "temp" else 0xE, (id_ >> 3) & 0xF, (id_ & 7) << 1, n5, n6, n7, n5, n6]
    par = (sum(bin(n[i]).count("1") for i in (5, 6, 7)) + (n[4] & 1)) % 2
    n[4] |= par
    n.append(sum(n) & 0xF)
    bits = []
    for x in n:
        bits += int_bits(x, 4)
    assert len(bits) == 44
    return pwm_pairs(bits, 550, 1400, 1000, repeats, frame_gap=frame_gap)


def fineoffset_wh2(id_, temp_c, hum, repeats=2, wh5=False):
    if wh5:
        t = int(round(temp_c * 10)) + 400
    else:
        t = int(round(abs(temp_c) * 10)) | (0x800 if temp_c < 0 else 0)
    b = [0x40 | ((id_ >> 4) & 0xF), ((id_ & 0xF) << 4) | ((t >> 8) & 0xF), t & 0xFF, hum & 0xFF]
    b.append(crc8(b, 0x31, 0))
    bits = bytes_bits(b)
    bits = ([1] * 7 + bits) if wh5 else ([1] * 8 + bits)
    return pwm_pairs(bits, 544, 1524, 1036, repeats, frame_gap=4000.0)


def ev1527(address20, data4, repeats=6, T=468.0):
    code = ((address20 & 0xFFFFF) << 4) | (data4 & 0xF)
    pairs = []
    for _ in range(repeats):
        for b in int_bits(code, 24):
            pairs.append((3 * T, T) if b else (T, 3 * T))
        pairs.append((T, 31 * T))
    return pairs


def oregon_thgr(id_, channel, temp_c, hum, battery_ok=True, rolling_id=0x5A, repeats=2, wh68=True, flip_bit=None):
    """Oregon Scientific v2.1 THGR228N (68 data bits) / THGR122N (76)."""
    t = int(round(abs(temp_c) * 10))
    n = [0x1, 0xD, 0x2, 0x0, channel & 0xF, rolling_id & 0xF, (rolling_id >> 4) & 0xF, 0 if battery_ok else 4,
         t % 10, (t // 10) % 10, (t // 100) % 10, 8 if temp_c < 0 else 0, hum % 10, hum // 10, 0]
    s = sum(n)
    n += [s & 0xF, (s >> 4) & 0xF]
    if not wh68:
        n += [0, 0]
    data = []
    for x in n:
        data += [(x >> k) & 1 for k in range(4)]        # LSB first
    if flip_bit is not None:                            # test hook: corrupt one payload bit
        data[flip_bit] ^= 1
    raw = [0x55 >> (7 - i) & 1 for i in range(8)] * 4 + int_bits(0x99, 8)
    for d in data:
        raw += [1 - d, d]
    pairs = []
    for r in range(repeats):
        pr = manchester_zerobit_pairs(raw)
        pr[-1] = (pr[-1][0], 6000.0)
        pairs += pr
    return pairs


def hideki_ts04(rolling_code, channel, temp_c, hum, battery_ok=True, repeats=3, temp_only=False):
    T = int(round(abs(temp_c) * 10))
    d2, d1, d0 = T // 100, (T // 10) % 10, T % 10
    chc = channel if channel < 5 else channel + 1
    p = [(chc << 5) | (rolling_code & 0xF), 0, 0x1E, (d1 << 4) | d0,
         (0x80 if temp_c >= 0 else 0) | (0x40 if battery_ok else 0) | d2]
    if temp_only:
        p[1] = (5 << 1)
    else:
        p[1] = (7 << 1)
        p += [((hum // 10) << 4) | (hum % 10), 0x00]
    q = [reflect8(x) for x in p]
    q.append(xor_bytes(q))
    q.append(crc8(q, 0x07, 0))
    raw = [0, 0, 0, 0, 0, 1, 1, 0, 1]
    for x in q:
        raw += [1 - ((x >> (7 - k)) & 1) for k in range(8)] + [1 - parity8(x)]
    pairs = []
    for _ in range(repeats):
        pr = dmc_pairs(raw)
        pr[-1] = (pr[-1][0], 6000.0)
        pairs += pr
    return pairs


def fineoffset_wh25(id_, temp_c, hum, pressure_hpa, battery_ok=True, repeats=2, lead_zero_bits=40):
    """FSK frame as (mark, space) pairs, plus the leading space (us)."""
    t = int(round(temp_c * 10)) + 400
    pr = int(round(pressure_hpa * 10))
    b = [0xE0 | ((id_ >> 4) & 0xF), ((id_ & 0xF) << 4) | (0 if battery_ok else 8) | ((t >> 8) & 3), t & 0xFF, hum & 0xFF,
         (pr >> 8) & 0xFF, pr & 0xFF]
    b.append(sum(b) & 0xFF)
    x = xor_bytes(b[:6])
    b.append(((x & 0x0F) << 4) | (x >> 4))
    bits = []
    for r in range(repeats):
        bits += [0] * lead_zero_bits + bytes_bits([0xAA, 0x2D, 0xD4] + b) + [0] * 8
    return nrz_pairs(bits, 58.0)


# ------------------------------------------------------------------------------------------------ modulators

class Tx:
    """One transmission: edges in seconds (absolute), rendered as OOK or 2-FSK around an offset carrier."""

    def __init__(self, t0: float, pairs, kind: str = "ook", amp: float = 0.2, freq_hz: float = 433.92e6,
                 dev_hz: float = 35e3, pre_gap_us: float = 0.0, lead_s: float = 0.002) -> None:
        t = t0 + lead_s + pre_gap_us * 1e-6
        e = []
        for p, g in pairs:
            e += [t, t + p * 1e-6]
            t += (p + min(g, 1e5)) * 1e-6
        self.edges = np.array(e, dtype=np.float64)
        self.t_on = t0
        self.t_off = (self.edges[-1] if len(e) else t0) + lead_s
        self.kind, self.amp, self.freq, self.dev = kind, amp, freq_hz, dev_hz
        if kind == "fsk" and len(e):
            seg = np.diff(self.edges)
            sign = np.where(np.arange(len(seg)) % 2 == 0, 1.0, -1.0)
            self._cum = np.concatenate(([0.0], np.cumsum(sign * seg)))

    def render(self, center: float, fs: float, idx: np.ndarray) -> np.ndarray | None:
        t = idx / fs
        i0, i1 = np.searchsorted(t, [self.t_on, self.t_off])
        if i1 <= i0:
            return None
        tt = t[i0:i1]
        ii = idx[i0:i1]
        off = self.freq - center
        ph = 2 * np.pi * (np.mod(off * ii, fs) / fs)
        j = np.searchsorted(self.edges, tt, side="right") - 1
        if self.kind == "ook":
            env = (j & 1) == 0
            env = env & (j >= 0)
            amp = self.amp * env
        else:
            amp = np.full(len(tt), self.amp)
            jj = np.maximum(j, 0)
            lvl = np.where(jj % 2 == 0, 1.0, -1.0)
            S = np.where(j >= 0, self._cum[jj] + lvl * (tt - self.edges[jj]), -(tt - self.edges[0]))
            ph = ph + 2 * np.pi * self.dev * S
        out = np.zeros(len(t), dtype=np.complex64)
        out[i0:i1] = (amp * np.exp(1j * ph)).astype(np.complex64)
        return out


def render_train(pairs, fs: float, *, kind="ook", amp=0.2, noise=0.01, f_off=0.0, pre_s=0.01, post_s=0.03, seed=1,
                 dev_hz=35e3, pre_gap_us=0.0, center=433.92e6) -> np.ndarray:
    """Convenience for tests: IQ of one isolated transmission with noise (starts `pre_s` after sample 0)."""
    tx = Tx(pre_s, pairs, kind, amp, center + f_off, dev_hz, pre_gap_us)
    n = int((tx.t_off + post_s) * fs)
    idx = np.arange(n, dtype=np.int64)
    x = tx.render(center, fs, idx)
    rng = np.random.default_rng(seed)
    nz = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * (noise / math.sqrt(2))
    out = nz.astype(np.complex64)
    if x is not None:
        out += x
    return out


# ------------------------------------------------------------------------------------------------ demo traffic

def _unknown_pairs(rng, repeats=3):
    """A made-up PPM protocol (no decoder knows it): pulse 250 us, gap 750/1500 us, 56 bits."""
    bits = [int(x) for x in rng.integers(0, 2, 56)]
    return ppm_pairs(bits, 250, 750, 1500, 6000, repeats)


class DemoSensor:
    def __init__(self, name, freq, period, offset, kind, amp, build) -> None:
        self.name, self.freq, self.period, self.offset, self.kind, self.amp, self.build = name, freq, period, offset, kind, amp, build


def _wave(t, base, amp, period, phase):
    return base + amp * math.sin(2 * math.pi * t / period + phase)


class IsmDemo:
    """Fake sensors around 433.92 MHz on a fixed schedule so that transmissions never overlap (see test_ism)."""

    CYCLE = 30.0

    def __init__(self, seed: int = 7) -> None:
        self.seed = seed
        S = self._sensors()
        self.sensors = S
        self._cache = lru_cache(maxsize=96)(self._build_tx)

    def _sensors(self):
        def nexus_b(k, t, rng):
            return nexus(62, 1, round(_wave(t, 21.5, 2.0, 400, 0.3), 1), int(_wave(t, 46, 6, 300, 1.0)), repeats=12)

        def lacrosse_b(k, t, rng):
            # temperature frame pair, then a humidity frame pair 0.5 s later (second element is a time offset)
            return [(0.0, lacrosse_tx(21, "temp", round(_wave(t, 18.4, 1.5, 500, 0.9), 1))),
                    (0.5, lacrosse_tx(21, "hum", int(_wave(t, 61, 5, 350, 2.0))))]

        def oregon_b(k, t, rng):
            return oregon_thgr(0x5A, 2, round(_wave(t, 23.1, 1.2, 600, 0.1), 1), int(_wave(t, 52, 4, 420, 2.2)))

        def wh2_b(k, t, rng):
            return fineoffset_wh2(0xB3, round(_wave(t, 6.8, 2.5, 700, 1.3), 1), int(_wave(t, 78, 6, 500, 0.4)))

        def acurite_b(k, t, rng):
            return acurite609(0x4E, round(_wave(t, 19.7, 1.0, 450, 2.6), 1), int(_wave(t, 40, 5, 380, 1.7)), battery_ok=(k % 7 != 6))

        def prologue_b(k, t, rng):
            return prologue(0x95, 3, round(_wave(t, 15.2, 1.8, 520, 0.8), 1), int(_wave(t, 66, 5, 410, 0.2)))

        def hideki_b(k, t, rng):
            return hideki_ts04(7, 1, round(_wave(t, 12.6, 3.0, 800, 1.9), 1), int(_wave(t, 58, 7, 640, 0.6)))

        def wh25_b(k, t, rng):
            pairs, pre = fineoffset_wh25(0x1D, round(_wave(t, 22.6, 0.8, 900, 0.0), 1), int(_wave(t, 41, 3, 600, 1.1)),
                                         round(_wave(t, 1002.0, 4.0, 1200, 0.5), 1))
            return (pairs, pre)

        def remote_b(k, t, rng):
            # alternate between a doorbell and a garage remote
            return ev1527(0x6B1A4, 0x1 if k % 2 == 0 else 0x8, repeats=int(rng.integers(5, 9)))

        def unknown_b(k, t, rng):
            return _unknown_pairs(np.random.default_rng([self.seed, 99]))

        return [
            DemoSensor("Nexus", 433.92e6 + 2500, 10.0, 1.0, "ook", 0.20, nexus_b),
            DemoSensor("LaCrosse", 433.92e6 - 4200, 10.0, 3.0, "ook", 0.12, lacrosse_b),
            DemoSensor("Oregon", 433.92e6 + 900, 15.0, 5.0, "ook", 0.16, oregon_b),
            DemoSensor("WH2", 433.92e6 - 1800, 15.0, 7.5, "ook", 0.25, wh2_b),
            DemoSensor("Acurite", 433.92e6 + 5200, 15.0, 9.0, "ook", 0.10, acurite_b),
            DemoSensor("Prologue", 433.92e6 - 3000, 30.0, 15.0, "ook", 0.14, prologue_b),
            DemoSensor("Hideki", 433.92e6 + 3300, 30.0, 14.0, "ook", 0.18, hideki_b),
            DemoSensor("WH25", 433.92e6 + 1500, 30.0, 17.5, "fsk", 0.15, wh25_b),
            DemoSensor("Remote", 433.92e6 - 500, 30.0, 27.5, "ook", 0.30, remote_b),
            DemoSensor("Unknown", 433.92e6 + 4000, 30.0, 25.0, "ook", 0.15, unknown_b),
        ]

    def _build_tx(self, si: int, k: int):
        s = self.sensors[si]
        t0 = s.offset + k * s.period
        rng = np.random.default_rng([self.seed, si, k])
        res = s.build(k, t0, rng)
        txs = []
        if s.kind == "fsk":
            pairs, pre = res
            txs.append(Tx(t0, pairs, "fsk", s.amp, s.freq, pre_gap_us=pre))
        elif isinstance(res, list) and res and isinstance(res[0], tuple) and isinstance(res[0][1], list):
            for dt, pairs in res:
                # repeat count 2 frames inside lacrosse_tx are separated by 29 ms: one Tx per sub frame group
                txs.append(Tx(t0 + dt, pairs, "ook", s.amp, s.freq))
        else:
            txs.append(Tx(t0, res, "ook", s.amp, s.freq))
        return txs

    def transmissions(self, t_from: float, t_to: float):
        """[(sensor index, k, Tx)] overlapping [t_from, t_to] (cached)."""
        out = []
        for si, s in enumerate(self.sensors):
            k0 = max(0, int(math.floor((t_from - s.offset - 3.0) / s.period)))
            k1 = int(math.floor((t_to - s.offset) / s.period))
            for k in range(k0, k1 + 1):
                for tx in self._cache(si, k):
                    if tx.t_off >= t_from and tx.t_on <= t_to:
                        out.append((si, k, tx))
        return out

    def render(self, center: float, fs: float, idx: np.ndarray):
        if idx.size == 0:
            return None
        t0, t1 = idx[0] / fs, idx[-1] / fs
        out = None
        for si, k, tx in self.transmissions(t0, t1):
            if abs(tx.freq - center) > fs / 2 - 20e3:
                continue
            y = tx.render(center, fs, idx)
            if y is not None:
                out = y if out is None else out + y
        return out

    def intervals(self, horizon: float):
        """(t_on, t_off, sensor name) of every transmission in [0, horizon] (used by the overlap test)."""
        return sorted((tx.t_on, tx.t_off, self.sensors[si].name) for si, k, tx in self.transmissions(0.0, horizon))
