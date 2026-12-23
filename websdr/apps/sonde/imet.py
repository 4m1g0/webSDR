"""InterMet iMet-4 (iMet-1-RS): narrow FM, Bell 202 AFSK 1200 bd (mark 1200 Hz), 8N1 bytes, packets with CRC-16.

Packet layout ported from ``imet4iq.c`` of projecthorus/radiosonde_auto_rx (GPL-3, zilog80).  The sonde sends no serial number and no
date; the app names it after its frequency.
"""
from __future__ import annotations

import struct

import numpy as np

from .fec import crc16

BAUD, MARK, SPACE = 1200, 1200.0, 2200.0
DEVIATION = 3000.0
CRC_INIT = 0x1D0F
SIZE = {0x01: 14, 0x02: 18, 0x04: 20}                           # basic PTU, GPS, enhanced PTU
MAX_BYTES = 90
_SYNC = "1" * 12 + "0100000001"                                 # idle, then the byte 01 (start, LSB first, stop)


def decode(data: bytes) -> dict | None:
    """Packets of one transmission."""
    out, pos = {}, 0
    while pos + 2 < len(data) and data[pos] == 1:
        k = data[pos + 1]
        n = SIZE.get(k) or (data[pos + 2] + 5 if k == 3 else 0)
        p = data[pos:pos + n]
        if not n or len(p) < n:
            break
        if crc16(p[:-2], CRC_INIT) == p[-2] << 8 | p[-1]:
            if k in (1, 4):
                num, t, u = struct.unpack_from("<H", p, 2)[0], *struct.unpack_from("<hH", p, 7)
                out.update(frame=num, pressure=int.from_bytes(p[4:7], "little") / 100, temp=t / 100, humidity=u / 100, battery=p[11] / 10)
            elif k == 2:
                lat, lon, alt, sats = struct.unpack_from("<ffHB", p, 2)
                out["sats"] = sats
                if p[13] < 24 and p[14] < 60 and p[15] < 61:
                    out["clock"] = "%02d:%02d:%02d" % tuple(p[13:16])
                if abs(lat) <= 90 and abs(lon) <= 180 and (lat or lon) and sats:
                    out.update(lat=float(lat), lon=float(lon), alt=alt - 5000.0)
            else:
                out["xdata"] = p[3:-2].hex().upper()
        elif k == 3:
            break
        pos += n
    return {"type": "iMet", "subtype": "iMet-4", "serial": "", "ecc": 0, **out} if "frame" in out or "sats" in out else None


class ImetModem:
    """Same interface as ``dsp.Modem``: push(samples) -> [(telemetry, offset Hz, level dB, start)]."""

    def __init__(self, rate: float) -> None:
        self.rate, self.sps = rate, rate / BAUD
        self._n = round(self.sps)
        h = np.array([1.0 if c == "1" else -1.0 for c in _SYNC])
        self._h = (h - h.mean()) / np.sqrt(((h - h.mean()) ** 2).sum())
        self.polarity = 1
        self.reset()

    def reset(self) -> None:
        self._x = np.zeros(1, np.complex64)
        self._base, self._scan = 0, 1

    def shift(self, hz: float) -> None:
        self._x *= np.exp(-2j * np.pi * hz / self.rate * np.arange(len(self._x))).astype(np.complex64)

    def push(self, x: np.ndarray) -> list[tuple]:
        self._x = np.concatenate((self._x, x))
        n, sps, k = self._n, self.sps, len(self._h)
        whole = int((MAX_BYTES * 10 + k + 2) * sps)
        out = []
        if len(self._x) < whole + 2 * self.rate / 10:
            return out
        d = np.angle(self._x[1:] * np.conj(self._x[:-1])).astype(np.float32)
        t = np.arange(len(d)) / self.rate
        s = np.zeros(len(d) - n + 1, np.float32)               # s[i]: mark minus space over the bit that starts at sample i
        for f, sign in ((MARK, 1.0), (SPACE, -1.0)):
            c = np.concatenate(([0], np.cumsum(d * np.exp(-2j * np.pi * f * t))))
            s += (sign * np.abs(c[n:] - c[:-n])).astype(np.float32)
        end = len(self._x) - whole
        off = np.round(np.arange(k) * sps).astype(int)
        while (a := self._scan - self._base) < end:
            v = np.stack([s[a + o:end + n + o] for o in off])
            v = v - v.mean(axis=0)
            score = self._h.astype(np.float32) @ v / np.sqrt((v * v).sum(axis=0) + 1e-9)
            hit = np.flatnonzero(score[:end - a] > 0.8)
            if not len(hit):
                self._scan = self._base + end
                break
            i = int(hit[0])
            i += int(np.argmax(score[i:i + n]))
            r, last = self._bytes(s, a + i + (k - 10) * sps)
            if r is None:
                self._scan += i + n
                continue
            e = min(int(last), len(d))
            lvl = 10 * np.log10(float(np.mean(np.abs(self._x[a + i:e]) ** 2)) + 1e-20)
            out.append((r, float(np.mean(d[a + i:e])) * self.rate / 2 / np.pi, lvl, self._base + a + i))
            self._scan = self._base + max(e, a + i + n)
        cut = self._scan - self._base - 1
        if cut > 0:
            self._x, self._base = self._x[cut:], self._base + cut
        return out

    def _bytes(self, s: np.ndarray, pos: float) -> tuple[dict | None, float]:
        """8N1 bytes from the start bit at ``pos`` on; every byte corrects the timing with its start edge."""
        data = bytearray()
        w = np.arange(10) * self.sps
        el = self.sps / 5
        for _ in range(MAX_BYTES):
            m = []
            for o in (0.0, -el, el):
                b = s[np.minimum(np.round(pos + o + w).astype(int), len(s) - 1)]
                m.append(b)
            if m[0][0] > 0 or m[0][9] < 0:                     # no start or stop bit: end of the transmission
                break
            data.append(int(np.packbits(m[0][1:9] > 0, bitorder="little")[0]))
            e = np.abs(m[2]).sum() - np.abs(m[1]).sum()
            pos += 10 * self.sps + (np.sign(e) * min(1.0, 4 * abs(e) / np.abs(m[0]).sum()))
        return decode(bytes(data)), pos


class Imet:
    name = "iMet-4"

    def __init__(self, memory: dict | None = None) -> None:
        pass

    def modem(self, rate: float) -> ImetModem:
        return ImetModem(rate)


def make_gps(lat: float, lon: float, alt: float, sats: int, h: int, m: int, s: int) -> bytes:
    p = b"\x01\x02" + struct.pack("<ffHB3B", lat, lon, round(alt) + 5000, sats, h, m, s)
    return p + crc16(p, CRC_INIT).to_bytes(2, "big")


def make_ptu(num: int, p: float, t: float, u: float, batt: float) -> bytes:
    b = b"\x01\x04" + struct.pack("<H", num) + round(p * 100).to_bytes(3, "little") + struct.pack("<hHB3h", round(t * 100), round(u * 100),
                                                                                                round(batt * 10), 0, 0, 0)
    return b + crc16(b, CRC_INIT).to_bytes(2, "big")


def modulating(data: bytes, rate: float, idle: int = 30) -> np.ndarray:
    """AFSK audio (+-1) of a transmission with ``idle`` mark bits on both sides."""
    bits = [1] * idle + [b for c in data for b in [0] + [c >> i & 1 for i in range(8)] + [1]] + [1] * idle
    k = np.minimum((np.arange(int(len(bits) * rate / BAUD)) * BAUD / rate).astype(int), len(bits) - 1)
    return np.sin(2 * np.pi * np.cumsum(np.where(np.array(bits)[k] > 0, MARK, SPACE)) / rate)
