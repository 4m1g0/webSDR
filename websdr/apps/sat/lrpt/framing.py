"""CCSDS frame layer for Meteor-M LRPT: ASM, derandomizer, VCDU / M_PDU parsing, source-packet reassembly.

Frame (CADU) = 4 byte ASM 0x1ACFFC1D + 1020 bytes of pseudo-randomised, RS(255,223) interleaved (depth 4) data.
After derandomisation and Reed-Solomon, the first 892 bytes are the VCDU:

    0-1  version(2) | spacecraft id(8) | virtual channel id(6)
    2-4  VCDU counter (24 bit)
    5    signalling (replay flag etc.)
    6-7  insert zone (Meteor-M uses a 2 byte insert zone)
    8-9  M_PDU header: 5 spare bits | first header pointer (11 bits; 2047 = no packet starts in this frame)
    10-  packet zone (882 bytes)

Source packets: 6 byte primary header (version/type/sec-hdr/APID(11), seq flags(2)+count(14), length-1) followed
by an 8 byte time stamp (day, ms of day, us) and the application data.

Layout and field meanings follow artlav's ``meteor_decoder`` (met_packet.pas, met_to_data.pas; GPL-3.0).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

import numpy as np

ASM_BYTES = bytes.fromhex("1ACFFC1D")
FRAME_BYTES = 1024
DATA_BYTES = 1020
VCDU_BYTES = 892
PACKET_ZONE_OFFSET = 10
NO_HEADER = 2047


def _prand() -> np.ndarray:
    """CCSDS pseudo-randomiser: x^8+x^7+x^5+x^3+1, all-ones seed, period 255 bits*8 = 255 bytes."""
    r = [1] * 8
    out = []
    for _ in range(255 * 8):
        out.append(r[7])
        fb = r[7] ^ r[4] ^ r[2] ^ r[0]
        r = [fb] + r[:7]
    return np.packbits(np.array(out, dtype=np.uint8))


PRAND = _prand()
_PRAND_FULL = np.tile(PRAND, 5)[:DATA_BYTES]


def derandomize(data: np.ndarray) -> np.ndarray:
    """XOR the 1020 data bytes (everything after the ASM) with the pseudo-random sequence (self-inverse)."""
    return np.bitwise_xor(np.asarray(data, dtype=np.uint8), _PRAND_FULL[:len(data)])


randomize = derandomize


@dataclass
class Packet:
    apid: int
    seq: int  # 14 bit packet sequence counter
    seq_flags: int
    day: int
    ms: int
    us: int
    data: bytes  # application data after the 14 byte header
    vcid: int = 0


@dataclass
class Vcdu:
    version: int
    scid: int
    vcid: int
    counter: int
    hdr_ptr: int
    zone: bytes


def parse_vcdu(b: bytes) -> Optional[Vcdu]:
    if len(b) < PACKET_ZONE_OFFSET:
        return None
    w = (b[0] << 8) | b[1]
    version = w >> 14
    scid = (w >> 6) & 0xFF
    vcid = w & 0x3F
    counter = (b[2] << 16) | (b[3] << 8) | b[4]
    hdr_ptr = ((b[8] << 8) | b[9]) & 0x7FF
    return Vcdu(version, scid, vcid, counter, hdr_ptr, bytes(b[PACKET_ZONE_OFFSET:VCDU_BYTES]))


def parse_packet(p: bytes) -> Optional[Packet]:
    """Parse one complete source packet (including the 6 byte primary header)."""
    if len(p) < 14:
        return None
    w = (p[0] << 8) | p[1]
    apid = w & 0x7FF
    seq = ((p[2] << 8) | p[3]) & 0x3FFF
    flags = p[2] >> 6
    day = (p[6] << 8) | p[7]
    ms = (p[8] << 24) | (p[9] << 16) | (p[10] << 8) | p[11]
    us = (p[12] << 8) | p[13]
    return Packet(apid, seq, flags, day, ms, us, bytes(p[14:]))


class PacketAssembler:
    """Reassembles source packets that span VCDU packet zones (per virtual channel)."""

    def __init__(self):
        self._partial = {}  # vcid -> bytearray
        self._last = {}  # vcid -> last counter
        self.gaps = 0

    def feed(self, v: Vcdu) -> List[Packet]:
        out: List[Packet] = []
        if v.version == 0 or v.vcid == 0 or v.vcid == 63:
            return out
        zone = v.zone
        part = self._partial.get(v.vcid)
        last = self._last.get(v.vcid)
        self._last[v.vcid] = v.counter
        contiguous = last is not None and v.counter == ((last + 1) & 0xFFFFFF)
        if not contiguous:
            if last is not None:
                self.gaps += 1
            part = None
            self._partial.pop(v.vcid, None)
        if part is not None:
            if v.hdr_ptr == NO_HEADER:
                part += zone
                self._partial[v.vcid] = part
                pk = self._try_complete(v.vcid, part, out)
                return out
            part += zone[:v.hdr_ptr]
            self._try_complete(v.vcid, part, out, final=True)
            self._partial.pop(v.vcid, None)
        elif v.hdr_ptr == NO_HEADER:
            return out
        off = v.hdr_ptr
        n = len(zone)
        while off < n:
            rest = n - off
            if rest < 6:
                self._partial[v.vcid] = bytearray(zone[off:])
                break
            plen = ((zone[off + 4] << 8) | zone[off + 5]) + 7
            if plen > rest:
                self._partial[v.vcid] = bytearray(zone[off:])
                break
            self._emit(zone[off:off + plen], v.vcid, out)
            off += plen
        return out

    def _try_complete(self, vcid, part, out, final=False):
        if len(part) < 6:
            return
        plen = ((part[4] << 8) | part[5]) + 7
        if len(part) >= plen:
            self._emit(bytes(part[:plen]), vcid, out)
            self._partial.pop(vcid, None)

    @staticmethod
    def _emit(raw, vcid, out):
        p = parse_packet(raw)
        if p is not None and p.apid != 2047:
            p.vcid = vcid
            out.append(p)


def build_vcdu(counter: int, scid: int, vcid: int, hdr_ptr: int, zone: bytes) -> bytes:
    """Compose an 892 byte VCDU (used by the test encoder)."""
    assert len(zone) == VCDU_BYTES - PACKET_ZONE_OFFSET
    hdr = bytearray(10)
    w = (1 << 14) | ((scid & 0xFF) << 6) | (vcid & 0x3F)
    hdr[0], hdr[1] = w >> 8, w & 0xFF
    hdr[2], hdr[3], hdr[4] = (counter >> 16) & 0xFF, (counter >> 8) & 0xFF, counter & 0xFF
    hdr[8], hdr[9] = (hdr_ptr >> 8) & 7, hdr_ptr & 0xFF
    return bytes(hdr) + zone


def build_packet(apid: int, seq: int, ms: int, data: bytes, day: int = 0, us: int = 0) -> bytes:
    body = day.to_bytes(2, "big") + ms.to_bytes(4, "big") + us.to_bytes(2, "big") + data
    hdr = ((apid & 0x7FF).to_bytes(2, "big") + (0xC000 | (seq & 0x3FFF)).to_bytes(2, "big")
           + (len(body) - 1).to_bytes(2, "big"))
    return hdr + body
