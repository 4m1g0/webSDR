"""HDLC framing and AX.25 UI frames (pure Python, no I/O).

* ``crc16`` -- CRC-16/X.25 (CCITT, reflected, init 0xFFFF, final xor 0xFFFF) as used for the AX.25 FCS.
* ``HdlcEncoder`` helpers (``hdlc_bits``) and the streaming ``HdlcDecoder`` (flags, bit un-stuffing, abort, FCS).
* ``encode_frame`` / ``parse_frame`` -- AX.25 addresses (source, destination, digipeater path with H bits), control, PID, info.
"""
from __future__ import annotations

import re

FLAG = 0x7E
MIN_FRAME = 18           # 2 addresses (14) + control + PID + FCS (2)
MAX_FRAME = 400


# ------------------------------------------------------------------ CRC

def _make_table() -> list[int]:
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x8408 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC_TABLE = _make_table()


def crc16(data: bytes) -> int:
    """CRC-16/X.25 of ``data``."""
    c = 0xFFFF
    for b in data:
        c = (c >> 8) ^ _CRC_TABLE[(c ^ b) & 0xFF]
    return c ^ 0xFFFF


def add_fcs(frame: bytes) -> bytes:
    c = crc16(frame)
    return frame + bytes((c & 0xFF, c >> 8))


# ------------------------------------------------------------------ HDLC bits

def hdlc_bits(frame: bytes, preamble_flags: int = 8, tail_flags: int = 2, with_fcs: bool = True) -> list[int]:
    """Bits (before NRZI) of ``flags + stuffed(frame + FCS) + flags``, every byte LSB first."""
    data = add_fcs(frame) if with_fcs else frame
    bits: list[int] = []
    for _ in range(preamble_flags):
        bits.extend((0, 1, 1, 1, 1, 1, 1, 0))
    ones = 0
    for byte in data:
        for k in range(8):
            b = (byte >> k) & 1
            bits.append(b)
            if b:
                ones += 1
                if ones == 5:
                    bits.append(0)
                    ones = 0
            else:
                ones = 0
    for _ in range(max(1, tail_flags)):
        bits.extend((0, 1, 1, 1, 1, 1, 1, 0))
    return bits


class HdlcDecoder:
    """Bit-serial HDLC receiver: feed NRZI-decoded bits, get FCS-checked frames (without the FCS).

    ``bad_fcs`` counts frames of plausible length that failed the check.
    """

    def __init__(self) -> None:
        self.reset()
        self.bad_fcs = 0

    def reset(self) -> None:
        self._ones = 0
        self._buf: list[int] = []
        self._in = False

    def feed(self, bits) -> list[bytes]:
        out: list[bytes] = []
        ones, buf, inframe = self._ones, self._buf, self._in
        for b in bits:
            if b:
                ones += 1
                if inframe:
                    if ones >= 7:                      # abort sequence
                        inframe = False
                        buf = []
                    else:
                        buf.append(1)
                continue
            # a zero bit
            if ones == 6:                              # flag: 0 1111110 (the leading 0 and six 1s are in buf)
                if inframe and len(buf) >= 7 + 8 * MIN_FRAME:
                    f = self._finish(buf[:-7])
                    if f is not None:
                        out.append(f)
                inframe = True
                buf = []
            elif ones >= 7:
                inframe = False
                buf = []
            elif ones == 5:                            # stuffed zero
                pass
            elif inframe:
                buf.append(0)
                if len(buf) > 8 * (MAX_FRAME + 2):
                    inframe = False
                    buf = []
            ones = 0
        self._ones, self._buf, self._in = ones, buf, inframe
        return out

    def _finish(self, bits: list[int]) -> bytes | None:
        n = len(bits)
        if n % 8 or n < 8 * MIN_FRAME or n > 8 * MAX_FRAME:
            return None
        data = bytearray()
        for i in range(0, n, 8):
            v = 0
            for k in range(8):
                v |= bits[i + k] << k
            data.append(v)
        fcs = data[-1] << 8 | data[-2]
        body = bytes(data[:-2])
        if crc16(body) != fcs:
            self.bad_fcs += 1
            return None
        return body


# ------------------------------------------------------------------ AX.25

_CALL_RE = re.compile(r"^[A-Z0-9]{1,6}$")


def _enc_addr(call: str, last: bool, h: bool = False) -> bytes:
    call = call.strip().upper()
    h = h or call.endswith("*")
    call = call.rstrip("*")
    base, _, ssid = call.partition("-")
    if not _CALL_RE.match(base):
        raise ValueError(f"bad callsign {call!r}")
    s = int(ssid) if ssid else 0
    if not 0 <= s <= 15:
        raise ValueError("SSID out of range")
    b = bytes((ord(c) << 1) for c in base.ljust(6))
    return b + bytes((0x60 | (0x80 if h else 0) | (s << 1) | (1 if last else 0),))


def encode_frame(src: str, dst: str, path: list[str] | tuple = (), info: bytes | str = b"", pid: int = 0xF0,
                 control: int = 0x03) -> bytes:
    """AX.25 UI frame without FCS. Path entries may carry a trailing ``*`` (H bit set)."""
    if isinstance(info, str):
        info = info.encode("utf-8")
    addrs = [dst, src, *path]
    if len(addrs) > 10:
        raise ValueError("too many digipeaters")
    out = bytearray()
    for i, a in enumerate(addrs):
        out += _enc_addr(a, i == len(addrs) - 1, h=(i >= 2 and a.endswith("*")))
    out += bytes((control, pid))
    return bytes(out) + info


def _dec_addr(b: bytes) -> tuple[str, bool, bool] | None:
    chars = []
    for x in b[:6]:
        if x & 1:
            return None
        c = chr(x >> 1)
        chars.append(c)
    call = "".join(chars).rstrip()
    if not _CALL_RE.match(call):
        return None
    ssid = (b[6] >> 1) & 0x0F
    return (f"{call}-{ssid}" if ssid else call), bool(b[6] & 0x80), bool(b[6] & 1)


def parse_frame(frame: bytes) -> dict | None:
    """Parse an AX.25 frame (without FCS). Returns None when the address field is not valid.

    Result: ``{"src","dst","path":[{"call","h"}],"control","pid","info":bytes,"ui":bool}``.
    """
    if len(frame) < 16:
        return None
    addrs = []
    pos = 0
    while True:
        if pos + 7 > len(frame) or len(addrs) >= 10:
            return None
        a = _dec_addr(frame[pos:pos + 7])
        if a is None:
            return None
        addrs.append(a)
        pos += 7
        if a[2]:
            break
    if len(addrs) < 2 or pos + 1 > len(frame):
        return None
    control = frame[pos]
    pos += 1
    ui = (control & 0xEF) == 0x03
    pid = frame[pos] if ui and pos < len(frame) else None
    if ui:
        pos += 1
    return {"dst": addrs[0][0], "src": addrs[1][0],
            "path": [{"call": c, "h": h} for c, h, _ in addrs[2:]],
            "control": control, "pid": pid, "info": bytes(frame[pos:]), "ui": ui}


def path_str(path: list[dict]) -> str:
    return ",".join(p["call"] + ("*" if p["h"] else "") for p in path)


def text(b: bytes) -> str:
    """Bytes of an information field as text (UTF-8 when valid, else Latin-1)."""
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("latin-1")


def tnc2(fr: dict) -> str:
    """TNC-2 monitor format ``SRC>DST,DIGI*,DIGI:info`` (control characters other than TAB shown as '.')."""
    head = f"{fr['src']}>{fr['dst']}"
    if fr["path"]:
        head += "," + path_str(fr["path"])
    info = text(fr["info"]).replace("\r", "").replace("\n", " ")
    info = "".join(ch if ch >= " " or ch == "\t" else "." for ch in info)
    return f"{head}:{info}"
