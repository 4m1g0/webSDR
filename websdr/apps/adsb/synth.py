"""Mode S encoder (CRC-24 parity, CPR encode), 2 MS/s PPM modulator and the deterministic ADS-B demo traffic.

``AdsbDemo.render(center, fs, idx)`` is a pure function of the sample index (like ``LoraDemo``): any chunking of the
sample stream produces the same samples.  Every message is rendered at sub-sample timing with a smoothed (band-limited)
pulse shape, a random carrier offset/phase and an amplitude that depends on the distance to the demo receiver.
"""
from __future__ import annotations

import math

import numpy as np

from .modes import CHARSET, cpr_nl, crc24

DEMO_CENTER = (40.4, -3.7)                 # fictional receiver / map centre (near Madrid)
FREQ_HZ = 1090e6


# ------------------------------------------------------------------------------------------------ encoder
def _alt_q(alt_ft: float) -> int:
    n = int(round((alt_ft + 1000) / 25.0))
    n = max(0, min(n, 0x7FF))
    return n


def _ac12(alt_ft: float | None) -> int:
    if alt_ft is None:
        return 0
    n = _alt_q(alt_ft)
    return ((n & 0x7F0) << 1) | 0x10 | (n & 0x0F)


def with_parity(data: bytes) -> bytes:
    """Append the CRC-24 parity (DF11 with II=0, DF17/18)."""
    return data + crc24(data).to_bytes(3, "big")


def with_ap(data: bytes, icao: int) -> bytes:
    """Append address parity (DF0/4/5/16/20/21): CRC xor ICAO address."""
    return data + (crc24(data) ^ icao).to_bytes(3, "big")


def cpr_encode(lat: float, lon: float, odd: bool, surface: bool = False) -> tuple[int, int]:
    span = 90.0 if surface else 360.0
    i = 1 if odd else 0
    dlat = span / (60 - i)
    yz = math.floor(131072 * ((lat % dlat) / dlat) + 0.5)
    rlat = dlat * (yz / 131072.0 + math.floor(lat / dlat))
    ni = max(cpr_nl(rlat) - i, 1)
    dlon = span / ni
    xz = math.floor(131072 * ((lon % dlon) / dlon) + 0.5)
    return yz & 0x1FFFF, xz & 0x1FFFF


def _df17(icao: int, me: bytes, ca: int = 5, df: int = 17) -> bytes:
    return with_parity(bytes([(df << 3) | ca]) + icao.to_bytes(3, "big") + me)


def encode_ident(icao: int, callsign: str, category: str = "A3", ca: int = 5) -> bytes:
    tc = {"D": 1, "C": 2, "B": 3, "A": 4}[category[0]]
    cs = (callsign.upper() + " " * 8)[:8]
    bits = 0
    for ch in cs:
        bits = (bits << 6) | (CHARSET.index(ch) if ch != " " else 32)
    return _df17(icao, bytes([(tc << 3) | int(category[1])]) + bits.to_bytes(6, "big"), ca)


def _pos_me(tc_byte0: int, mid1: int, mid2_hi: int, lat: float, lon: float, odd: bool, surface: bool) -> bytes:
    la, lo = cpr_encode(lat, lon, odd, surface)
    return bytes([tc_byte0, mid1, (mid2_hi << 4) | (int(odd) << 2) | (la >> 15), (la >> 7) & 0xFF,
                  ((la & 0x7F) << 1) | (lo >> 16), (lo >> 8) & 0xFF, lo & 0xFF])


def encode_airborne_pos(icao: int, alt_ft: float | None, lat: float, lon: float, odd: bool, tc: int = 11, ca: int = 5) -> bytes:
    a = _ac12(alt_ft)
    me = _pos_me(tc << 3, a >> 4, a & 0xF, lat, lon, odd, False)
    return _df17(icao, me, ca)


def encode_surface_pos(icao: int, mov: int, track: float | None, lat: float, lon: float, odd: bool, tc: int = 7, ca: int = 5) -> bytes:
    trk = int(round((track or 0) * 128 / 360)) & 0x7F
    me = _pos_me((tc << 3) | ((mov >> 4) & 7), ((mov & 0xF) << 4) | (8 if track is not None else 0) | (trk >> 4), trk & 0xF,
                 lat, lon, odd, True)
    return _df17(icao, me, ca)


def encode_velocity(icao: int, gs: float, track: float, vrate: float, ca: int = 5) -> bytes:
    ve, vn = gs * math.sin(math.radians(track)), gs * math.cos(math.radians(track))
    ew, ns = int(round(abs(ve))) + 1, int(round(abs(vn))) + 1
    vr = int(round(abs(vrate) / 64.0)) + 1
    me = bytes([(19 << 3) | 1, ((1 if ve < 0 else 0) << 2) | ((ew >> 8) & 3), ew & 0xFF,
                ((1 if vn < 0 else 0) << 7) | (ns >> 3), ((ns & 7) << 5) | ((1 if vrate < 0 else 0) << 3) | ((vr >> 6) & 7),
                (vr & 0x3F) << 2, 0])
    return _df17(icao, me, ca)


def encode_df11(icao: int, ca: int = 5) -> bytes:
    return with_parity(bytes([(11 << 3) | ca]) + icao.to_bytes(3, "big"))


def encode_df4(icao: int, alt_ft: float, fs: int = 0) -> bytes:
    n = _alt_q(alt_ft)
    return with_ap(bytes([(4 << 3) | fs, 0, (n >> 6) & 0x1F, ((n & 0x20) << 2) | ((n & 0x10) << 1) | 0x10 | (n & 0xF)]), icao)


def encode_id13(squawk: str) -> int:
    a, b, c, d = (int(ch) for ch in squawk)
    bit = lambda v, k: (v >> k) & 1
    order = [bit(c, 0), bit(a, 0), bit(c, 1), bit(a, 1), bit(c, 2), bit(a, 2), 0, bit(b, 0), bit(d, 0), bit(b, 1), bit(d, 1),
             bit(b, 2), bit(d, 2)]
    v = 0
    for x in order:
        v = (v << 1) | x
    return v


def encode_df5(icao: int, squawk: str, fs: int = 0) -> bytes:
    v = encode_id13(squawk)
    return with_ap(bytes([(5 << 3) | fs, 0, (v >> 8) & 0x1F, v & 0xFF]), icao)


# ------------------------------------------------------------------------------------------------ modulator
HI = 8                                      # high-resolution samples per microsecond for the pulse shape
_KERNEL = None


def _shape_kernel() -> np.ndarray:
    global _KERNEL
    if _KERNEL is None:
        sig = 0.2 * HI                      # receiver filter: bandlimits the envelope to roughly +-1 MHz (what 2 MS/s can represent)
        x = np.arange(-int(4 * sig), int(4 * sig) + 1)
        k = np.exp(-0.5 * (x / sig) ** 2)
        _KERNEL = (k / k.sum()).astype(np.float64)
    return _KERNEL


_ENV_CACHE: dict[bytes, np.ndarray] = {}


def envelope_hires(msg: bytes) -> np.ndarray:
    """Band-limited amplitude envelope of one message at HI samples/us, starting 1 us before the preamble."""
    env = _ENV_CACHE.get(msg)
    if env is not None:
        return env
    nb = len(msg) * 8
    n_us = 1 + 8 + nb + 1
    w = np.zeros(n_us * HI)

    def pulse(t0_us: float, dur: float = 0.5) -> None:
        a, b = int(round((t0_us + 1) * HI)), int(round((t0_us + 1 + dur) * HI))
        w[a:b] = 1.0
    for t in (0.0, 1.0, 3.5, 4.5):
        pulse(t)
    bits = np.unpackbits(np.frombuffer(msg, np.uint8))
    for i, b in enumerate(bits):
        pulse(8.0 + i + (0.0 if b else 0.5))
    env = np.convolve(w, _shape_kernel(), mode="same")
    if len(_ENV_CACHE) > 512:
        _ENV_CACHE.clear()
    _ENV_CACHE[msg] = env
    return env


def render_message(msg: bytes, t_us: np.ndarray) -> np.ndarray:
    """Envelope at times ``t_us`` (microseconds relative to the start of the preamble); 0 outside the message."""
    env = envelope_hires(msg)
    pos = (t_us + 1.0) * HI
    return np.interp(pos, np.arange(len(env)), env, left=0.0, right=0.0)


def modulate(msgs, fs: float = 2e6, *, gap_us: float = 60.0, amp: float = 0.5, cfo: float = 0.0, lead_us: float = 40.0,
             noise: float = 0.0, offset_us: float = 0.0, seed: int = 1) -> np.ndarray:
    """Complex baseband of a list of messages (bytes) separated by ``gap_us`` (testing helper).  ``offset_us`` shifts
    the whole burst by a fraction of a sample to exercise sample-phase handling."""
    rng = np.random.default_rng(seed)
    t = lead_us
    starts = []
    for m in msgs:
        starts.append(t)
        t += 8 + len(m) * 8 + gap_us
    total = t + lead_us
    n = int(total * fs / 1e6)
    tt = np.arange(n) * 1e6 / fs - offset_us
    env = np.zeros(n)
    for s, m in zip(starts, msgs):
        env += render_message(m, tt - s)
    ph = rng.uniform(0, 2 * np.pi)
    x = amp * env * np.exp(1j * (2 * np.pi * cfo * tt * 1e-6 + ph))
    if noise:
        x = x + noise / np.sqrt(2) * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return x.astype(np.complex64)


# ------------------------------------------------------------------------------------------------ demo traffic
class _Plane:
    def __init__(self, icao, callsign, cat, cx_km, cy_km, r_km, kts, th0, cw, alt, alt_amp, alt_per, squawk, emergency=False):
        self.icao, self.callsign, self.cat = icao, callsign, cat
        self.cx, self.cy, self.r = cx_km * 1000.0, cy_km * 1000.0, r_km * 1000.0
        self.v = kts * 0.514444
        self.th0, self.cw = th0, 1.0 if cw else -1.0
        self.alt, self.alt_amp, self.alt_per = alt, alt_amp, alt_per
        self.squawk, self.emergency = squawk, emergency
        self.omega = self.cw * self.v / self.r

    def state(self, t: float, centre=DEMO_CENTER):
        th = self.th0 + self.omega * t
        e, n = self.cx + self.r * math.sin(th), self.cy + self.r * math.cos(th)
        ve, vn = self.cw * self.v * math.cos(th), -self.cw * self.v * math.sin(th)
        lat = centre[0] + math.degrees(n / 6371000.0)
        lon = centre[1] + math.degrees(e / (6371000.0 * math.cos(math.radians(centre[0]))))
        a = 2 * math.pi / self.alt_per
        alt = self.alt + self.alt_amp * math.sin(a * t)
        vr = self.alt_amp * a * math.cos(a * t) * 60.0
        gs = self.v / 0.514444
        trk = (math.degrees(math.atan2(ve, vn)) + 360) % 360
        return lat, lon, alt, gs, trk, vr, math.hypot(e, n) / 1000.0

    def sq_at(self, t: float) -> str:
        if self.emergency and (t % 240.0) > 150.0:
            return "7700"
        return self.squawk


# (kind, period s, phase)
_KINDS = {"pos": 0.5, "vel": 0.5, "ident": 5.0, "df4": 2.3, "df5": 3.1, "df11": 1.1}


class AdsbDemo:
    """Deterministic synthetic traffic: ``render(center_hz, sample_rate, idx)`` -> complex64 (or None)."""

    def __init__(self, seed: int = 1090, centre=DEMO_CENTER) -> None:
        self.seed, self.centre = int(seed), centre
        self.planes = [
            _Plane(0x3C6444, "DLH4KA", "A3", 10, 20, 90, 430, 0.5, True, 36000, 1500, 700, "2201"),
            _Plane(0x4840D6, "KLM1023", "A3", -30, 10, 150, 470, 2.0, False, 38000, 1000, 900, "3412"),
            _Plane(0x40621D, "BAW462", "A3", 0, -40, 60, 390, 4.0, True, 31000, 4000, 480, "4021"),
            _Plane(0x346093, "IBE3267", "A3", 20, 0, 40, 330, 1.0, False, 25000, 3000, 420, "5063"),
            _Plane(0x4CA2B9, "RYR8FM", "A3", -10, -10, 120, 450, 5.0, True, 37000, 800, 800, "1000"),
            _Plane(0x343D2A, "VLG1842", "A3", 40, -20, 70, 410, 3.0, False, 28000, 5000, 600, "7000", emergency=True),
            _Plane(0x34500B, "EXS72", "A2", -50, 30, 100, 300, 0.2, True, 12000, 4000, 300, "2150"),
            _Plane(0x3C0A5E, "ECLQJ", "A1", 5, 5, 25, 110, 2.5, True, 4500, 1500, 240, "7000"),
        ]
        self._ev_cache: dict = {}
        self._frame_cache: dict = {}

    # -- scheduling -------------------------------------------------------------------------------------
    def _event(self, pi: int, kind: str, n: int) -> tuple[float, float]:
        key = (pi, kind, n)
        v = self._ev_cache.get(key)
        if v is None:
            per = _KINDS[kind]
            r = np.random.default_rng([self.seed, pi, list(_KINDS).index(kind), n & 0xFFFFFFFF]).random(2)
            off = (pi * 0.137 + list(_KINDS).index(kind) * 0.071) % 1.0 * per
            v = (n * per + off + (r[0] - 0.5) * 0.6 * per, 0.35 + 0.65 * float(r[1]))     # (time, per-message gain 0.35..1.0)
            if len(self._ev_cache) > 4096:
                self._ev_cache.clear()
            v = self._ev_cache.setdefault(key, v)
        return v

    def frame(self, pi: int, kind: str, n: int) -> tuple[float, bytes, float]:
        """(start time s, message bytes, amplitude) of event ``n`` of ``kind`` for plane ``pi``."""
        key = (pi, kind, n)
        hit = self._frame_cache.get(key)
        if hit is not None:
            return hit
        p = self.planes[pi]
        t0, gain = self._event(pi, kind, n)
        lat, lon, alt, gs, trk, vr, dist = p.state(t0, self.centre)
        if kind == "pos":
            msg = encode_airborne_pos(p.icao, alt, lat, lon, bool(n & 1), tc=11 if alt < 40000 else 12)
        elif kind == "vel":
            msg = encode_velocity(p.icao, gs, trk, vr)
        elif kind == "ident":
            msg = encode_ident(p.icao, p.callsign, p.cat)
        elif kind == "df4":
            msg = encode_df4(p.icao, alt)
        elif kind == "df5":
            msg = encode_df5(p.icao, p.sq_at(t0))
        else:
            msg = encode_df11(p.icao)
        amp = float(np.clip(25.0 / max(dist, 8.0), 0.04, 0.8)) * gain
        res = (t0, msg, amp)
        if len(self._frame_cache) > 2048:
            self._frame_cache.clear()
        self._frame_cache[key] = res
        return res

    def render(self, center_hz: float, sample_rate: float, idx) -> np.ndarray | None:
        fs = float(sample_rate)
        if abs(FREQ_HZ - center_hz) > fs / 2 - 100e3:
            return None
        idx = np.asarray(idx)
        t_a, t_b = idx[0] / fs, (idx[-1] + 1) / fs
        dur = 130e-6
        out = None
        t = None
        for pi in range(len(self.planes)):
            for kind, per in _KINDS.items():
                n0 = int(math.floor((t_a - dur) / per)) - 1
                n1 = int(math.floor(t_b / per)) + 1
                for n in range(max(n0, 0), n1 + 1):
                    t0 = self._event(pi, kind, n)[0]
                    if t0 >= t_b or t0 + dur <= t_a:
                        continue
                    _, msg, amp = self.frame(pi, kind, n)
                    if out is None:
                        out = np.zeros(len(idx), np.complex64)
                        t = idx / fs
                    rr = np.random.default_rng([self.seed, 99, pi, n & 0xFFFFFFFF, list(_KINDS).index(kind)]).random(2)
                    cfo = (rr[0] - 0.5) * 40e3 + (FREQ_HZ - center_hz)
                    lo = max(0, int((t0 - t_a) * fs) - 2)
                    hi = min(len(idx), int((t0 + dur - t_a) * fs) + 3)
                    if hi <= lo:
                        continue
                    ts = t[lo:hi] - t0
                    env = render_message(msg, ts * 1e6)
                    out[lo:hi] += (amp * env * np.exp(1j * (2 * np.pi * cfo * ts + rr[1] * 2 * np.pi))).astype(np.complex64)
        return out
