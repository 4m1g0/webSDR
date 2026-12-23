"""Vaisala RS41 (-SG, -SGP, -SGM): 4800 bd GFSK, 320 (or 518) byte frames.

Frame layout, whitening, calibration table offsets and the PTU formulas are ported from rs1729/RS ``demod/mod/rs41mod.c`` (GPL-3,
zilog80; humidity and pressure there after DF9DQ).  Bytes are sent least significant bit first and xored with a 64 byte mask.

    0x000 header (8)   0x008 Reed-Solomon parity 2 x 24   0x038 0x0F / 0xF0 = normal / extended frame   0x039 blocks
    block: id, length, data, CRC-16 (little endian): 79 status, 7A measurements, 7C GPS time, 7D GPS raw, 7B ECEF, 7E xdata, 76 fill
"""
from __future__ import annotations

import math
import struct

import numpy as np

from .dsp import Modem
from .fec import RS_K, RS_R, crc16, rs_decode
from .geo import GPS_EPOCH, LEAP, course, ecef_to_geo, ecef_to_neu, gps_time

HEADER = "0000100001101101010100111000100001000100011010010100100000011111"
HEADER_BYTES = bytes.fromhex("8635f44093df1a60")
MASK = np.frombuffer(bytes.fromhex(
    "96833e51b14908983205590ef944c6262160c2ea795d6da15469470cdce85cf1"
    "f776827f0799a22c937c3063f5102e61d0bcb4b606aaf423786e3baebf7b4cc1"), dtype=np.uint8)
STD_LEN, EXT_LEN = 320, 518
BAUD, DEVIATION = 4800, 2350.0
_FIXED = {0x39: 0x7928, 0x65: 0x7A2A, 0x93: 0x7C1E, 0xB5: 0x7D59, 0x112: 0x7B15}
_FILL = bytes([0x76, 0x11] + [0] * 17 + [0xEC, 0xC7])           # empty block that ends a normal frame, at 0x12B


def whiten(b: np.ndarray, start: int = 0) -> np.ndarray:
    return b ^ MASK[(start + np.arange(len(b))) % 64]


def _positions(cw: int, length: int) -> np.ndarray:
    """Frame index of every used byte of a codeword (0 / 1): parity, then every other message byte."""
    return np.concatenate((8 + 24 * cw + np.arange(RS_R), np.arange(56 + cw, length, 2)))


def correct(frame: np.ndarray, weak: np.ndarray | None = None) -> tuple[np.ndarray, int]:
    """Reed-Solomon over a de-whitened frame; ``weak`` = reliability per byte, for erasures.  Returns (frame, corrected or -1)."""
    out, total = frame.copy(), 0
    for cw in (0, 1):
        ix = _positions(cw, len(frame))
        word = np.zeros(RS_R + RS_K, np.uint8)
        word[:len(ix)] = frame[ix]
        r = _valid(rs_decode(word), len(ix), word)
        if r is None and weak is not None:
            order = np.argsort(weak[ix])
            for e in (8, 14, 18, 20):                           # generalised minimum distance: distrust the weakest bytes
                r = _valid(rs_decode(word, order[:e]), len(ix), word)
                if r is not None:
                    break
        if r is None:
            total = -1
            continue
        out[ix] = r[0][:len(ix)]
        if total >= 0:
            total += r[1]
    return out, total


def _valid(r, used: int, word):
    return None if r is None or r[0][used:].any() else r        # the shortened part is known to be zero


def blocks(frame: np.ndarray) -> dict[int, bytes]:
    """Blocks with a correct CRC: {id << 8 | length: data}; 7E blocks are joined."""
    b, out, pos = frame.tobytes(), {}, 0x39
    while pos + 4 <= len(b):
        n = b[pos + 1]
        data = b[pos + 2:pos + 2 + n]
        if pos + 4 + n <= len(b) and crc16(data) == b[pos + 2 + n] | b[pos + 3 + n] << 8:
            key = b[pos] << 8 | n
            if b[pos] == 0x7E:
                key, data = 0x7E00, out.get(0x7E00, b"") + (b"#" if 0x7E00 in out else b"") + data[1:]
            out[key] = data
        elif pos not in _FIXED or _FIXED[pos] != b[pos] << 8 | n:
            nxt = [p for p in _FIXED if p > pos]                # length not to be trusted: go on at the next usual place
            if not nxt:
                break
            pos = min(nxt)
            continue
        pos += 4 + n
    return out


def _u24(b: bytes, i: int) -> int:
    return b[i] | b[i + 1] << 8 | b[i + 2] << 16


class Calibration:
    """The 51 x 16 byte table that a sonde repeats, one row per frame."""

    def __init__(self) -> None:
        self.data = bytearray(51 * 16)
        self.have: set[int] = set()

    def add(self, row: int, data: bytes) -> None:
        if row < 51:
            self.data[row * 16:row * 16 + 16] = data
            self.have.add(row)

    def has(self, a: int, e: int) -> bool:
        return all(r in self.have for r in range(a // 16, (e - 1) // 16 + 1))

    def floats(self, pos: int, n: int = 1):
        return struct.unpack_from(f"<{n}f", self.data, pos) if self.has(pos, pos + 4 * n) else None

    def text(self, pos: int, n: int) -> str | None:
        if not self.has(pos, pos + n):
            return None
        return "".join(chr(c) for c in bytes(self.data[pos:pos + n]).split(b"\0")[0] if 32 <= c < 127)

    def u16(self, pos: int) -> int | None:
        return self.data[pos] | self.data[pos + 1] << 8 if self.has(pos, pos + 2) else None


def temperature(m: tuple, rf, co, cal) -> float | None:
    """Platinum resistor: counts of sensor and of the two reference resistors ``rf`` -> deg C."""
    f, f1, f2 = m
    if f2 == f1:
        return None
    g = (f2 - f1) / (rf[1] - rf[0])
    r = (f / g - (f1 * rf[1] - f2 * rf[0]) / (f2 - f1)) * cal[0]
    return (co[0] + co[1] * r + co[2] * r * r + cal[1]) * (1.0 + cal[2])


def saturation_pressure(tc: float) -> float:
    """Water vapour over liquid water, Pa (Hyland and Wexler)."""
    t = tc + 273.15
    return math.exp(-5800.2206 / t + 1.3914993 + 6.5459673 * math.log(t) - 4.8640239e-2 * t + 4.1764768e-5 * t * t - 1.4452093e-8 * t ** 3)


def standard_pressure(h: float) -> float:
    """Barometric formula, hPa."""
    k = 9.80665 * 0.0289644 / 8.31446
    for hb, pb, tb, lb in ((32000.0, 8.6802, 228.65, 0.0028), (20000.0, 54.7489, 216.65, 0.001), (11000.0, 226.321, 216.65, 0.0),
                           (-1e9, 1013.25, 288.15, -0.0065)):
        if h > hb:
            hb = max(hb, 0.0)
            return pb * (math.exp(-k * (h - hb) / tb) if lb == 0 else (1.0 + lb * (h - hb) / tb) ** (-k / lb))


def humidity(m: tuple, cf, calh, matrix, corp, cort, t: float, th: float, p: float | None) -> float | None:
    f, f1, f2 = m
    if f2 == f1:
        return None
    cp = ((cf[0] + (cf[1] - cf[0]) * (f - f1) / (f2 - f1)) / calh[0] - 1.0) * calh[1]
    x = (th - 20.0) / 180.0
    if p:
        bar, c, corr = p / 1000.0, 1.0, 0.0
        for j in range(3):
            corr += corp[j] * (bar / (1.0 + corp[j] * bar) - c / (1.0 + corp[j])) * sum(cort[4 * j + k] * x ** k for k in range(4))
            c *= cp
        cp -= corr
    rh = sum(matrix[6 * j + k] * cp ** j * x ** k for j in range(7) for k in range(6))
    if not p and t < -40.0:
        rh += (t + 40.0) / 12.0
    return min(100.0, max(0.0, rh * saturation_pressure(th) / saturation_pressure(t)))


# order of the 25 pressure coefficients in the table at 0x25E
_P_ORDER = (0, 4, 8, 12, 16, 20, 24, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11)


def pressure(m: tuple, tp: int, coef) -> float | None:
    f, f1, f2 = m
    if f1 in (f2, f):
        return None
    c = [0.0] * 25
    for v, i in zip(coef, _P_ORDER):
        c[i] = v
    a0, a1 = c[24] / ((f - f1) / (f2 - f1)), tp * 0.01
    return sum(a0 ** j * a1 ** k * c[4 * j + k] for j in range(6) for k in range(4))


def ptu(data: bytes, cal: Calibration, alt: float | None) -> dict:
    """Temperature, humidity, pressure from a 7A2A / 7F1B block, as far as the calibration rows are known."""
    m = [_u24(data, 3 * i) for i in range(min(12, len(data) // 3))]
    out: dict = {}
    rf, co1, c1 = cal.floats(61, 2), cal.floats(77, 3), cal.floats(89, 3)
    if not (rf and co1 and c1) or rf[0] == rf[1]:
        return out
    t = temperature(m[0:3], rf, co1, c1)
    if t is None or not -120 < t < 80:
        return out
    out["temp"] = t
    p = None
    cp = cal.floats(606, 18)
    if len(m) >= 12 and len(data) >= 40 and cp and (cal.text(0x218, 10) or "").startswith("RS41-SGP"):
        p = pressure(m[9:12], struct.unpack_from("<h", data, 38)[0], cp)
        if p is not None and 0 < p < 1200:
            out["pressure"] = p
        else:
            p = None
    co2, c2, cf, calh = cal.floats(293, 3), cal.floats(305, 3), cal.floats(69, 2), cal.floats(117, 2)
    mat, corp, cort = cal.floats(125, 42), cal.floats(678, 3), cal.floats(698, 12)
    if co2 and c2 and cf and calh and mat and corp and cort and calh[0]:
        th = temperature(m[6:9], rf, co2, c2)
        if th is not None and -120 < th < 80:
            rh = humidity(m[3:6], cf, calh, mat, corp, cort, t, th, p or (standard_pressure(alt) if alt is not None else None))
            if rh is not None:
                out["humidity"] = rh
    return out


def _position(d: bytes, out: dict) -> None:
    x = [v / 100 for v in struct.unpack_from("<3i", d, 0)]
    v = [v / 100 for v in struct.unpack_from("<3h", d, 12)]
    if math.hypot(*x) < 6.2e6:
        return
    lat, lon, alt = ecef_to_geo(*x)
    if not -1000 < alt < 80000:
        return
    n, e, u = ecef_to_neu(lat, lon, v)
    out.update(lat=lat, lon=lon, alt=alt, speed=math.hypot(n, e), course=course(n, e), climb=u)


class Rs41:
    """Frame bytes -> telemetry.  ``memory`` keeps the calibration per serial (shared between channels, bounded by the owner)."""

    name = "RS41"

    def __init__(self, memory: dict) -> None:
        self.memory = memory

    def modem(self, rate: float) -> Modem:
        return Modem(rate, BAUD, DEVIATION, HEADER, (STD_LEN - 8) * 8, self.frame, cpb=1, bt=0.5, side=2)

    def frame(self, soft: np.ndarray):
        n = len(soft) // 8
        w = soft.reshape(n, 8)
        raw = np.packbits(w > 0, axis=1, bitorder="little").ravel()
        b = np.concatenate((np.frombuffer(HEADER_BYTES, np.uint8), whiten(raw, 8)))
        rel = np.concatenate((np.full(8, 9.0, np.float32), np.abs(w).min(axis=1)))
        ext = int(b[0x38]).bit_count() - 2 * int(b[0x38] & 0x0F).bit_count() > 0         # 0xF0
        if n == STD_LEN - 8:
            r = self.decode(b, rel)
            if r is None or (ext and r["ecc"] < 0):
                return (EXT_LEN - 8) * 8 if ext else r
            return r
        return self.decode(b, rel)

    def decode(self, b: np.ndarray, rel: np.ndarray | None = None) -> dict | None:
        fixed, ecc = correct(b, rel)
        if ecc < 0 and rel is not None:                         # once more with the bytes that are always the same
            c, r2 = b.copy(), rel.copy()
            for p, v in _FIXED.items():
                c[p], c[p + 1] = v >> 8, v & 0xFF
                r2[p:p + 2] = 9.0
            if len(b) == STD_LEN:
                c[0x12B:] = np.frombuffer(_FILL, np.uint8)
                r2[0x12B:] = 9.0
            f2, ecc = correct(c, r2)
            if ecc >= 0:
                fixed = f2
                ecc += int(np.count_nonzero(c != b))
        bl = blocks(fixed)
        st = bl.get(0x7928)
        if st is None:
            return None
        serial = st[2:10].decode("latin-1")
        if not (serial.isascii() and serial.isalnum()):
            return None
        cal = self.memory.setdefault(serial, None) or Calibration()
        self.memory[serial] = cal
        cal.add(st[23], st[24:40])
        out = {"type": "RS41", "subtype": cal.text(0x218, 10) or "RS41", "serial": serial, "frame": st[0] | st[1] << 8,
               "battery": st[10] / 10, "ecc": ecc}
        if 0x7C1E in bl:
            wk, tow = struct.unpack_from("<Hi", bl[0x7C1E], 0)
            if 1500 < wk < 4000 and 0 <= tow < 604800000:
                out["t"] = gps_time(wk, tow / 1000)
        if 0x7B15 in bl:
            _position(bl[0x7B15], out)
            out["sats"] = bl[0x7B15][18]
        if 0x8226 in bl:                                        # firmware with the u-blox M10: position and UTC date in one block
            d = bl[0x8226]
            _position(d, out)
            y, mo, da, h, mi, s, cs = struct.unpack_from("<H6B", d, 18)
            out["t"] = _utc(y, mo, da, h, mi, s + (cs / 100 if cs < 100 else 0))
        if 0x8329 in bl:
            out["sats"] = sum(bool(v & 15) + bool(v >> 4) for v in bl[0x8329][25:41])
        for k in (0x7A2A, 0x7F1B):
            if k in bl:
                out.update(ptu(bl[k], cal, out.get("alt")))
        if any(k >> 8 == 0x80 for k in bl):
            out["encrypted"] = True
            out["subtype"] = "RS41-SGM"
        if bl.get(0x7E00):
            out["xdata"] = "".join(chr(c) for c in bl[0x7E00] if 32 <= c < 127)
        if cal.has(0, 16):
            out["tx_freq"] = 400e6 + cal.data[3] * 40e3 + (cal.data[2] >> 6) * 10e3
        fw = cal.u16(0x15)
        if fw is not None:
            out["firmware"] = fw
        if st[23] == 0x32:                                      # running countdown to switch-off (burst kill), 0xFFFF = not active
            cd = st[24] | st[25] << 8
            out["burst_timer"] = None if cd == 0xFFFF else cd
        return {k: v for k, v in out.items() if v is not None or k == "burst_timer"}


def _utc(y, mo, d, h, mi, s) -> float | None:
    from datetime import datetime, timezone
    try:
        return datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp() + s
    except ValueError:
        return None


# ---------------------------------------------------------------- encoder (tests and demo)

def make_frame(serial: str, number: int, t: float, ecef, vel, sats: int, counts, tp: int, cal: bytes, row: int, battery: float = 2.8) -> bytes:
    """A complete whitened 320 byte frame (``t`` Unix time UTC; ``counts`` the 12 PTU counts; ``cal`` the 816 byte table)."""
    from .fec import rs_encode
    f = bytearray(STD_LEN)
    f[:8] = HEADER_BYTES
    f[0x38] = 0x0F
    tow = round((t - GPS_EPOCH + LEAP) * 1000)
    st = struct.pack("<H8sB", number & 0xFFFF, serial.encode(), round(battery * 10)) + bytes(12) + bytes([row]) + cal[row * 16:row * 16 + 16]
    pt = b"".join(int(c).to_bytes(3, "little") for c in counts) + bytes(2) + struct.pack("<h", tp) + bytes(2)
    g1 = struct.pack("<Hi", tow // 604800000, tow % 604800000) + b"\xff\0" * 12
    g3 = struct.pack("<3i3h", *(round(v * 100) for v in ecef), *(round(v * 100) for v in vel)) + bytes([sats, 5, 12])
    for pos, key, d in ((0x39, 0x7928, st), (0x65, 0x7A2A, pt), (0x93, 0x7C1E, g1), (0xB5, 0x7D59, bytes(0x59)), (0x112, 0x7B15, g3),
                        (0x12B, 0x7611, bytes(17))):
        assert len(d) == key & 0xFF, hex(key)
        f[pos:pos + 4 + len(d)] = key.to_bytes(2, "big") + d + crc16(d).to_bytes(2, "little")
    a = np.frombuffer(bytes(f), np.uint8).copy()
    for cw in (0, 1):
        ix = _positions(cw, STD_LEN)
        m = np.zeros(RS_K, np.uint8)
        m[:len(ix) - RS_R] = a[ix[RS_R:]]
        a[ix[:RS_R]] = rs_encode(m)[:RS_R]
    return whiten(a).tobytes()


def chips(frame: bytes) -> np.ndarray:
    """0/1 per symbol with the 40 bytes of preamble."""
    return np.unpackbits(np.frombuffer(b"\x55" * 40 + frame, np.uint8), bitorder="little")
