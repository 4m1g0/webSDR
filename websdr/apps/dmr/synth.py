"""DMR encoder and the demo repeater.

``DmrDemo.render(center_hz, fs, idx)`` is a pure function of the sample index: a repeater near 446 MHz (away from the demo signals of
the other apps) that repeats a 48 s script on its two slots: group and private calls with talker alias and position, a late entry, an
emergency call, an encrypted call, text messages, idle bursts, then a pause.  The voice frames are the AMBE silence frame.
"""
from __future__ import annotations

import numpy as np
from scipy import signal

from . import coding as C
from .dsp import BAUD, SYNC, UNIT_HZ, rrc_taps, sync_symbols
from .voice import frame_bits

DEMO_FREQ_HZ = 446.15625e6
IDLE = bytes.fromhex("ff83df1732094ed1e7cd8a91")              # PR FILL of TS 102 361-1 annex D
SILENCE = bytes.fromhex("b9e881526173002a6b")                 # AMBE+2 silence, 72 bits
FS48 = 48000
VOICE, DATA = 1, 0


def _dibits(b) -> np.ndarray:
    return C.DIBIT_SYM[np.asarray(b, np.uint8).reshape(-1, 2) @ [2, 1]].astype(np.float32)


# ------------------------------------------------------------------ bursts (132 symbols)

def data_burst(dt: int, info: np.ndarray, cc: int = 1, kind: str = "BS") -> np.ndarray:
    """``info``: 196 coded bits, or 98 symbols of the trellis code."""
    st = C.GOLAY_20_8.encode(np.concatenate((C.from_int(cc, 4), C.from_int(dt, 4))))
    sym = np.asarray(info, np.float32) if len(info) == 98 else _dibits(info)
    return np.concatenate((sym[:49], _dibits(st[:10]), sync_symbols(SYNC[kind][DATA]), _dibits(st[10:]), sym[49:]))


def lc_burst(lc: bytes, cc: int = 1, kind: str = "BS", term: bool = False) -> np.ndarray:
    mask = C.MASK_LC_TERM if term else C.MASK_LC_HEADER
    par = bytes(a ^ b for a, b in zip(C.rs129_parity(lc), mask))
    return data_burst(2 if term else 1, C.bptc_encode(C.bits(lc + par)), cc, kind)


def crc_burst(dt: int, body: bytes, cc: int = 1, kind: str = "BS") -> np.ndarray:
    """PI header, CSBK, MBC or data header: 10 bytes and their masked CRC."""
    mask = {0: C.MASK_PI, 3: C.MASK_CSBK, 4: C.MASK_MBC, 5: 0, 6: C.MASK_DATA}[dt]
    return data_burst(dt, C.bptc_encode(C.bits(body + C.crc16(body, mask).to_bytes(2, "big"))), cc, kind)


def voice_burst(n: int, frames: bytes | np.ndarray, emb: np.ndarray | None = None, cc: int = 1, kind: str = "BS") -> np.ndarray:
    """Burst A..F (0..5) of a superframe; ``frames``: 27 bytes, ``emb``: the 128 bits of an embedded LC."""
    v = C.bits(frames) if isinstance(frames, bytes) else np.asarray(frames, np.uint8)
    if n == 0:
        mid = sync_symbols(SYNC[kind][VOICE])
    else:
        lcss = (0, 1, 3, 3, 2, 0)[n] if emb is not None else 0
        e = C.QR_16_7.encode(np.concatenate((C.from_int(cc, 4), [0], C.from_int(lcss, 2))))
        sig = emb[32 * (n - 1):32 * n] if lcss else np.zeros(32, np.uint8)
        mid = _dibits(np.concatenate((e[:8], sig, e[8:])))
    return np.concatenate((_dibits(v[:108]), mid, _dibits(v[108:])))


# ------------------------------------------------------------------ messages

def lc_voice(dst: int, src: int, group: bool = True, so: int = 0, fid: int = 0) -> bytes:
    return bytes([0 if group else 3, fid, so]) + dst.to_bytes(3, "big") + src.to_bytes(3, "big")


def lc_alias(text: str, fmt: int) -> list[bytes]:
    """Talker alias as its header and blocks; format 0 = 7 bit, 1 = ISO 8 bit, 2 = UTF-8, 3 = UTF-16."""
    if fmt == 0:
        n, b = len(text), np.concatenate([C.from_int(ord(c), 7) for c in text])
        b = np.concatenate((C.from_int(n, 5), b))
    else:
        raw = text.encode(("", "latin-1", "utf-8", "utf-16-be")[fmt])
        n = len(raw) // 2 if fmt == 3 else len(raw)
        b = np.concatenate((C.from_int(n, 5), [0], C.bits(raw)))
    b = np.concatenate((C.from_int(fmt, 2), b))
    b = np.concatenate((b, np.zeros(-len(b) % 56, np.uint8)))
    return [bytes([4 + i, 0]) + C.to_bytes(b[56 * i:56 * i + 56]) for i in range(len(b) // 56)]


def lc_gps(lat: float, lon: float, err: int = 1) -> bytes:
    v = err << 49 | (round(lon * 2 ** 25 / 360) & 0x1FFFFFF) << 24 | round(lat * 2 ** 24 / 180) & 0xFFFFFF
    return bytes([8, 0]) + v.to_bytes(7, "big")


def call(dst: int, src: int, seconds: float, *, group: bool = True, so: int = 0, extra=(), cc: int = 1, kind: str = "BS", headers: int = 2,
         term: bool = True, pi: bytes | None = None, frames=None) -> list[np.ndarray]:
    """The bursts of one slot during a call: LC headers, superframes (the voice LC alternating with ``extra`` LCs), terminator."""
    lc = lc_voice(dst, src, group, so)
    out = [lc_burst(lc, cc, kind) for _ in range(headers)]
    if pi is not None:
        out.append(crc_burst(0, pi, cc, kind))
    seq = [lc]
    for x in extra:
        seq += [x, lc] if len(extra) < 2 else [x]
    seq = [C.emb_lc_encode(x) for x in seq]
    for k in range(max(1, round(seconds / 0.36))):
        for n in range(6):
            f = frames(6 * k + n) if frames else SILENCE * 3
            out.append(voice_burst(n, f, seq[k % len(seq)], cc, kind))
    if term:
        out.append(lc_burst(lc, cc, kind, term=True))
    return out


def packet(payload: bytes, dst: int, src: int, *, group: bool = False, rate: int = 7, confirmed: bool = False, sap: int = 4, dd: int | None = None,
           cc: int = 1, kind: str = "BS", preambles: int = 4) -> list[np.ndarray]:
    """Preamble CSBKs, data header and blocks (``rate``: data type 7 = 1/2, 8 = 3/4, 10 = 1)."""
    size = {7: 12, 8: 18, 10: 24}[rate] - (2 if confirmed else 0)
    nb = -(-(len(payload) + 4) // size)
    pad = nb * size - 4 - len(payload)
    data = payload + bytes(pad)
    data += C.crc32(data)
    a = dst.to_bytes(3, "big") + src.to_bytes(3, "big")
    top = (0x80 if group else 0) | (0x40 if confirmed else 0)
    if dd is not None:
        head = bytes([top | nb & 0x30 | 13, 10 << 4 | nb & 15]) + a + bytes([dd << 2 | 1, pad * 8])
    else:
        head = bytes([top | pad & 0x10 | (3 if confirmed else 2), sap << 4 | pad & 15]) + a + bytes([0x80 | nb, 0])
    out = [crc_burst(3, bytes([0xBD, 0, 0x80 | (0x40 if group else 0), nb + preambles - i]) + a, cc, kind) for i in range(preambles)]
    out.append(crc_burst(6, head, cc, kind))
    mask = {7: C.MASK9_R12, 8: C.MASK9_R34, 10: C.MASK9_R1}[rate]
    for i in range(nb):
        d = data[i * size:i * size + size]
        if confirmed:
            d = (i << 9 | C.crc9(d, i, mask)).to_bytes(2, "big") + d
        b = C.bits(d)
        out.append(data_burst(rate, C.bptc_encode(b) if rate == 7 else C.trellis_encode(b) if rate == 8
                              else np.concatenate((b[:96], np.zeros(4, np.uint8), b[96:])), cc, kind))
    return out


def udp(payload: bytes, port: int, src: int = 1, dst: int = 2) -> bytes:
    u = b"".join(x.to_bytes(2, "big") for x in (port, port, 8 + len(payload), 0)) + payload
    ip = bytearray(b"\x45\0" + (20 + len(u)).to_bytes(2, "big") + b"\0\1\0\0\x40\x11\0\0" + bytes([12]) + src.to_bytes(3, "big") + bytes([12]) + dst.to_bytes(3, "big"))
    s = sum(ip[i] << 8 | ip[i + 1] for i in range(0, 20, 2))
    s = (s & 0xFFFF) + (s >> 16)
    ip[10:12] = (~(s + (s >> 16)) & 0xFFFF).to_bytes(2, "big")
    return bytes(ip) + u


def tms(text: str, seq: int = 1) -> bytes:
    body = bytes([0xE0, 0, 0x80 | seq & 31, 4]) + text.encode("utf-16-le")
    return len(body).to_bytes(2, "big") + body


# ------------------------------------------------------------------ transmissions (symbols of 1/4800 s; NaN = carrier off)

def repeater(slot1: dict | list, slot2: dict | list, n: int, cc: int = 1, slc=None) -> np.ndarray:
    """``n`` 60 ms frames of a base station: each slot is a list of bursts or {frame number: list of bursts}; idle bursts fill the rest."""
    idle = data_burst(9, C.bptc_encode(C.bits(IDLE)), cc)
    plan = []
    for s in (slot1, slot2):
        row = [idle] * n
        for at, bl in (s if isinstance(s, dict) else {0: s}).items():
            row[at:at + len(bl)] = bl
        plan.append(row[:n])
    out, frag = [], np.zeros(68, np.uint8)
    for i in range(2 * n):
        if i % 4 == 0:
            a = [8 if plan[k][min(i // 2, n - 1)] is not idle else 0 for k in (0, 1)]
            info = C.from_int(1 << 24 | a[0] << 20 | a[1] << 16, 28) if slc is None else slc
            frag = C.short_lc_encode(info)
        burst = plan[i & 1][i // 2]
        out.append(_dibits(C.cach_encode(int(burst is not idle), i & 1, (1, 3, 3, 2)[i % 4], frag[17 * (i % 4):17 * (i % 4) + 17])))
        out.append(burst)
    return np.concatenate(out)


def mobile(bursts: list[np.ndarray]) -> np.ndarray:
    """One radio on its own: 27.5 ms bursts every 60 ms, carrier off in between."""
    off = np.full(156, np.nan, np.float32)
    return np.concatenate([np.concatenate((b, off)) for b in bursts])


def phase48(sym: np.ndarray, dev: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """Symbols -> (phase in radians, carrier on 0/1) at 48 kHz; ``dev`` scales the deviation."""
    sps = FS48 // BAUD
    h = rrc_taps(sps, 8)
    on = np.isfinite(sym)
    f = signal.upfirdn(h * sps, np.where(on, sym, 0), sps)[len(h) // 2:][:len(sym) * sps]
    g = np.repeat(on, sps)
    pad = np.concatenate((g[sps // 2:], np.zeros(sps // 2, bool))) | np.concatenate((np.zeros(sps // 2, bool), g[:-(sps // 2)]))
    return np.cumsum(f * (2 * np.pi * UNIT_HZ * dev / FS48)), (g | pad).astype(np.float32)


def modulate(sym: np.ndarray, fs: float, offset_hz: float = 0.0, *, dev: float = 1.0, amp: float = 1.0, lead: float = 0.05, tail: float = 0.1,
             invert: bool = False) -> np.ndarray:
    """IQ of a transmission (tests)."""
    ph, on = phase48(sym, -dev if invert else dev)
    n0, n1 = int(lead * fs), int((lead + tail) * fs)
    t = (np.arange(int(len(ph) * fs / FS48) + n1) - n0) * (FS48 / fs)
    k = np.arange(len(ph))
    a = np.interp(t, k, on, left=0, right=0)
    return (amp * a * np.exp(1j * (np.interp(t, k, ph) + 2 * np.pi * offset_hz / fs * np.arange(len(t))))).astype(np.complex64)


# ------------------------------------------------------------------ demo

def demo_symbols() -> np.ndarray:
    rng = np.random.default_rng(5)
    fr = np.zeros((64, 3, 4, 24), np.uint8)                       # "encrypted" voice: random bits with a valid first Golay word
    fr[:, :, 0, :0:-1] = C.GOLAY_23_12.encode(rng.integers(0, 2, (64, 3, 12), dtype=np.uint8))
    fr[:, :, 1, :23], fr[:, :, 2, :11], fr[:, :, 3, :14] = (rng.integers(0, 2, (64, 3, n), dtype=np.uint8) for n in (23, 11, 14))
    noise = [frame_bits(f) for f in fr]
    pi = bytes([0x21, 0x10, 5, 0x12, 0x34, 0x56, 0x78]) + (77).to_bytes(3, "big")
    sec = lambda t: round(t / 0.06)
    one = {
        sec(0.6): call(214, 1001, 6, extra=lc_alias("Ana, workshop", 0) + [lc_gps(40.4168, -3.7038)]),
        sec(9): call(1003, 1002, 5, group=False, extra=lc_alias("Unit 12 Muñoz", 1)),
        sec(17): packet(udp(tms("Meeting at 18:00, gate 3. ¿Café?"), 4007), 1001, 1004, confirmed=True),
        sec(21): call(9, 1005, 5, headers=0, extra=lc_alias("Zoë 🚒", 2)),
        sec(29): call(214, 1001, 4, so=0x80, extra=lc_alias("Ana, workshop", 0)),
    }
    two = {
        sec(2.4): call(77, 1010, 8, so=0x40, pi=pi, frames=lambda i: noise[i % 64]),
        sec(13): call(8, 1011, 7, extra=lc_alias("Señal Ñ2", 3)),
        sec(23): packet(udp("Repeater test, both slots in use".encode("utf-16-be"), 5016), 214, 1012, group=True, rate=8),
        sec(27): call(91, 1013, 8, term=False),
    }
    s = repeater(one, two, sec(39))
    return np.concatenate((s, np.full(48 * BAUD - len(s), np.nan, np.float32)))


class DmrDemo:
    def __init__(self, freq_hz: float = DEMO_FREQ_HZ, amp: float = 0.12) -> None:
        self.freq_hz, self.amp = float(freq_hz), amp
        self._ph: np.ndarray | None = None

    def render(self, center_hz: float, fs: float, idx: np.ndarray):
        off = self.freq_hz - center_hz
        if abs(off) > fs / 2 - 8000:
            return None
        if self._ph is None:
            ph, on = phase48(demo_symbols())
            self._ph, self._on = np.append(ph, ph[0]).astype(np.float32), np.append(on, on[0]) * np.float32(self.amp)
        k = len(self._ph) - 1
        pos = np.mod(idx * (FS48 / fs), k)
        i = np.minimum(pos.astype(np.int64), k - 1)
        fr = (pos - i).astype(np.float32)
        a = self._on[i]
        if not a.any():
            return None
        ph = self._ph[i] * (1 - fr) + self._ph[i + 1] * fr
        return (a * np.exp(1j * (2 * np.pi * (np.mod(off * idx, fs) / fs) + ph))).astype(np.complex64)
