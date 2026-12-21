"""Mode S / ADS-B message layer: CRC-24, error correction, field decoding and CPR position decoding.

Pure Python, no dependencies.  Bit 0 of a message is the MSB of byte 0.  Messages are 7 (short) or 14 (long) bytes.
References: ICAO Annex 10 vol. IV, DO-260B, "The 1090 MHz Riddle" (J. Sun).
"""
from __future__ import annotations

import math

GENERATOR = 0xFFF409                      # CRC-24 generator without the x^24 term
CHARSET = "#ABCDEFGHIJKLMNOPQRSTUVWXYZ#####_###############0123456789######"
SHORT_DF = {0, 4, 5, 11}
LONG_DF = {16, 17, 18, 19, 20, 21, 24}
VALID_DF = {0, 4, 5, 11, 16, 17, 18, 20, 21}
EMERGENCY_SQUAWKS = {"7500": "Hijack", "7600": "Radio failure", "7700": "Emergency"}


def _make_table() -> list[int]:
    t = []
    for i in range(256):
        c = i << 16
        for _ in range(8):
            c = ((c << 1) ^ GENERATOR) if c & 0x800000 else (c << 1)
        t.append(c & 0xFFFFFF)
    return t


_TABLE = _make_table()


def crc24(data: bytes) -> int:
    """CRC-24 of ``data`` (the parity that a transmitter would append)."""
    r = 0
    for b in data:
        r = ((r << 8) & 0xFFFFFF) ^ _TABLE[((r >> 16) ^ b) & 0xFF]
    return r


def remainder(msg: bytes) -> int:
    """Syndrome of a whole message: 0 for a valid DF17/18; the overlaid address (AP) for DF0/4/5/16/20/21."""
    return crc24(msg[:-3]) ^ int.from_bytes(msg[-3:], "big")


def msg_bits(df: int) -> int:
    return 112 if df >= 16 else 56


# Single-bit error syndromes (remainder of a zero message with only bit i set) -> bit index, per length
_SYND: dict[int, dict[int, int]] = {}


def _syndromes(nbits: int) -> dict[int, int]:
    s = _SYND.get(nbits)
    if s is None:
        s = {}
        nb = nbits // 8
        for i in range(nbits):
            m = bytearray(nb)
            m[i >> 3] |= 0x80 >> (i & 7)
            s[remainder(bytes(m))] = i
        _SYND[nbits] = s
    return s


def flip(msg: bytes, i: int) -> bytes:
    m = bytearray(msg)
    m[i >> 3] ^= 0x80 >> (i & 7)
    return bytes(m)


def fix_single_bit(msg: bytes) -> tuple[bytes, int] | None:
    """Try to repair one flipped bit of a DF17/18 message.  Returns (fixed message, bit index) or None."""
    r = remainder(msg)
    if r == 0:
        return msg, -1
    i = _syndromes(len(msg) * 8).get(r)
    if i is None:
        return None
    return flip(msg, i), i


# ------------------------------------------------------------------------------------------------ field helpers
def icao_str(b: bytes) -> str:
    return "%02X%02X%02X" % (b[0], b[1], b[2])


def decode_ac13(msg: bytes) -> int | None:
    """Altitude (ft) from the 13-bit AC field of DF0/4/16/20 (Q bit = 25 ft encoding only)."""
    m_bit, q_bit = msg[3] & 0x40, msg[3] & 0x10
    if m_bit:
        return None                                   # metric altitude: not supported
    if not q_bit:
        return _gillham_ac13(msg)
    n = ((msg[2] & 0x1F) << 6) | ((msg[3] & 0x80) >> 2) | ((msg[3] & 0x20) >> 1) | (msg[3] & 0x0F)
    return n * 25 - 1000


def decode_ac12(ac12: int) -> int | None:
    if ac12 & 0x10:
        n = ((ac12 & 0x0FE0) >> 1) | (ac12 & 0x000F)
        return n * 25 - 1000
    return None                                       # Gillham in ADS-B is very rare; not decoded


def _gillham_ac13(msg: bytes) -> int | None:
    """100 ft Gillham (Mode C) altitude."""
    id13 = ((msg[2] & 0x1F) << 8) | msg[3]
    # bit order MSB..LSB: C1 A1 C2 A2 C4 A4 X B1 D1 B2 D2 B4 D4
    names = ["C1", "A1", "C2", "A2", "C4", "A4", "X", "B1", "D1", "B2", "D2", "B4", "D4"]
    v = {n: (id13 >> (12 - i)) & 1 for i, n in enumerate(names)}
    if v["D1"] or not (v["C1"] or v["C2"] or v["C4"]):
        return None
    # 500 ft part: gray code D2 D4 A1 A2 A4 B1 B2 B4
    g = (v["D2"] << 7) | (v["D4"] << 6) | (v["A1"] << 5) | (v["A2"] << 4) | (v["A4"] << 3) | (v["B1"] << 2) | (v["B2"] << 1) | v["B4"]
    n500 = 0
    while g:
        n500 ^= g
        g >>= 1
    c = (v["C1"] << 2) | (v["C2"] << 1) | v["C4"]
    n100 = {1: 1, 3: 2, 2: 3, 6: 4, 4: 5}.get(c)
    if n100 is None:
        return None
    if n500 & 1:
        n100 = 6 - n100
    alt = n500 * 500 + n100 * 100 - 1300
    return alt if -1200 <= alt <= 126700 else None


def decode_id13(msg: bytes) -> str:
    """Squawk (4 octal digits) from the 13-bit identity field of DF5/21."""
    id13 = ((msg[2] & 0x1F) << 8) | msg[3]
    names = ["C1", "A1", "C2", "A2", "C4", "A4", "X", "B1", "D1", "B2", "D2", "B4", "D4"]
    v = {n: (id13 >> (12 - i)) & 1 for i, n in enumerate(names)}
    a = v["A4"] * 4 + v["A2"] * 2 + v["A1"]
    b = v["B4"] * 4 + v["B2"] * 2 + v["B1"]
    c = v["C4"] * 4 + v["C2"] * 2 + v["C1"]
    d = v["D4"] * 4 + v["D2"] * 2 + v["D1"]
    return f"{a}{b}{c}{d}"


# ------------------------------------------------------------------------------------------------ CPR
def cpr_nl(lat: float) -> int:
    lat = abs(lat)
    if lat == 0:
        return 59
    if lat == 87:
        return 2
    if lat > 87:
        return 1
    x = 1 - (1 - math.cos(math.pi / 30)) / math.cos(math.radians(lat)) ** 2
    return int(math.floor(2 * math.pi / math.acos(x)))


def _wrap_lat(x: float) -> float:
    return x - 360 if x >= 270 else x


def cpr_global(lat_e: int, lon_e: int, lat_o: int, lon_o: int, odd_latest: bool) -> tuple[float, float] | None:
    """Airborne global CPR decode of an even/odd pair (17-bit ints).  None if the pair straddles a latitude zone."""
    la0, la1, lo0, lo1 = lat_e / 131072.0, lat_o / 131072.0, lon_e / 131072.0, lon_o / 131072.0
    j = math.floor(59 * la0 - 60 * la1 + 0.5)
    rl0 = _wrap_lat(360.0 / 60 * ((j % 60) + la0))
    rl1 = _wrap_lat(360.0 / 59 * ((j % 59) + la1))
    if not (-90 <= rl0 <= 90 and -90 <= rl1 <= 90) or cpr_nl(rl0) != cpr_nl(rl1):
        return None
    if odd_latest:
        lat, nl = rl1, cpr_nl(rl1)
        ni = max(nl - 1, 1)
        m = math.floor(lo0 * (nl - 1) - lo1 * nl + 0.5)
        lon = 360.0 / ni * ((m % ni) + lo1)
    else:
        lat, nl = rl0, cpr_nl(rl0)
        ni = max(nl, 1)
        m = math.floor(lo0 * (nl - 1) - lo1 * nl + 0.5)
        lon = 360.0 / ni * ((m % ni) + lo0)
    if lon >= 180:
        lon -= 360
    return lat, lon


def cpr_local(lat_cpr: int, lon_cpr: int, odd: bool, ref_lat: float, ref_lon: float, span: float = 360.0) -> tuple[float, float]:
    """Local (single message) CPR decode relative to a reference within a quarter of a zone (~180 NM airborne)."""
    la, lo = lat_cpr / 131072.0, lon_cpr / 131072.0
    dlat = span / (59 if odd else 60)
    j = math.floor(ref_lat / dlat) + math.floor(0.5 + ((ref_lat % dlat) / dlat) - la)
    lat = dlat * (j + la)
    ni = max(cpr_nl(lat) - (1 if odd else 0), 1)
    dlon = span / ni
    m = math.floor(ref_lon / dlon) + math.floor(0.5 + ((ref_lon % dlon) / dlon) - lo)
    lon = dlon * (m + lo)
    if lon >= 180:
        lon -= 360
    elif lon < -180:
        lon += 360
    return lat, lon


def cpr_surface_global(lat_e, lon_e, lat_o, lon_o, odd_latest, ref_lat, ref_lon):
    """Surface global decode (90 degree zones); the quadrant is chosen closest to the reference position."""
    la0, la1, lo0, lo1 = lat_e / 131072.0, lat_o / 131072.0, lon_e / 131072.0, lon_o / 131072.0
    j = math.floor(59 * la0 - 60 * la1 + 0.5)
    rl0 = 90.0 / 60 * ((j % 60) + la0)
    rl1 = 90.0 / 59 * ((j % 59) + la1)
    if cpr_nl(rl0) != cpr_nl(rl1):
        return None
    lat = rl1 if odd_latest else rl0
    nl = cpr_nl(lat)
    ni = max(nl - (1 if odd_latest else 0), 1)
    m = math.floor(lo0 * (nl - 1) - lo1 * nl + 0.5)
    lon = 90.0 / ni * ((m % ni) + (lo1 if odd_latest else lo0))
    lat = min((lat, lat - 90), key=lambda x: abs(x - ref_lat))
    lon = min((((lon + 90 * k + 180) % 360) - 180 for k in range(4)), key=lambda x: abs(((x - ref_lon + 180) % 360) - 180))
    return lat, lon


# ------------------------------------------------------------------------------------------------ frame decoding
def decode_frame(msg: bytes, known_icao=None, fix_bits: int = 1, weak: list[int] | None = None) -> dict | None:
    """Validate and decode one demodulated message.

    ``known_icao(addr:int) -> bool`` says whether an address has been seen (needed for AP-overlaid DFs and for
    accepting error-corrected frames).  ``fix_bits``: 0 none, 1 single-bit syndrome repair, 2 also pairs among the
    ``weak`` (lowest-confidence) bit positions.  Returns None when the frame is not accepted.
    """
    df = msg[0] >> 3
    if df not in VALID_DF:
        return None
    nbits = msg_bits(df)
    msg = bytes(msg[:nbits // 8])
    known = known_icao or (lambda a: False)
    corrected = 0
    if df in (17, 18):
        r = remainder(msg)
        if r:
            fixed = None
            if fix_bits >= 1:
                f = fix_single_bit(msg)
                if f is not None:
                    fixed, corrected = f[0], 1
            if fixed is None and fix_bits >= 2 and weak:
                w = weak[:6]
                for a in range(len(w)):
                    for b in range(a + 1, len(w)):
                        cand = flip(flip(msg, w[a]), w[b])
                        if remainder(cand) == 0:
                            fixed, corrected = cand, 2
                            break
                    if fixed is not None:
                        break
            if fixed is None:
                return None
            msg = fixed
            if not known(int.from_bytes(msg[1:4], "big")):
                return None                    # a repaired frame from an unknown address is probably noise
        icao = icao_str(msg[1:4])
    elif df == 11:
        r = remainder(msg)
        addr = int.from_bytes(msg[1:4], "big")
        if r >= 80 or (r != 0 and not known(addr)):
            return None
        icao = icao_str(msg[1:4])
    else:                                      # DF0/4/5/16/20/21: address parity
        r = remainder(msg)
        if not known(r):
            return None
        icao = "%06X" % r
    out = {"raw": msg.hex().upper(), "df": df, "icao": icao, "corrected": corrected, "kind": "other"}
    if df == 11:
        out.update(kind="allcall", ca=msg[0] & 7)
    elif df in (4, 20):
        out.update(kind="alt", alt=decode_ac13(msg), fs=msg[0] & 7)
    elif df in (5, 21):
        sq = decode_id13(msg)
        out.update(kind="squawk", squawk=sq, fs=msg[0] & 7)
    elif df == 0 or df == 16:
        out.update(kind="alt", alt=decode_ac13(msg))
    elif df in (17, 18):
        _decode_me(msg, out)
    return out


def _decode_me(msg: bytes, out: dict) -> None:
    me = msg[4:11]
    tc = me[0] >> 3
    out["tc"] = tc
    if 1 <= tc <= 4:
        bits = int.from_bytes(me[1:7], "big")
        cs = "".join(CHARSET[(bits >> (42 - 6 * i)) & 63] for i in range(8))
        out.update(kind="ident", callsign=cs.replace("#", "").replace("_", " ").strip(),
                   category="%s%d" % ("DCBA"[tc - 1], me[0] & 7))
    elif 9 <= tc <= 18 or 20 <= tc <= 22:
        ac12 = (me[1] << 4) | (me[2] >> 4)
        alt = decode_ac12(ac12) if tc <= 18 else int(round(ac12 * 3.28084)) if ac12 else None
        if tc <= 18 and ac12 == 0:
            alt = None
        out.update(kind="pos", alt=alt, alt_src="baro" if tc <= 18 else "gnss", odd=bool(me[2] & 0x04),
                   lat_cpr=((me[2] & 3) << 15) | (me[3] << 7) | (me[4] >> 1), lon_cpr=((me[4] & 1) << 16) | (me[5] << 8) | me[6])
    elif 5 <= tc <= 8:
        mov = ((me[0] & 7) << 4) | (me[1] >> 4)
        gs = None
        if 1 <= mov <= 124:
            gs = _surface_speed(mov)
        track = (((me[1] & 0x07) << 4) | (me[2] >> 4)) * 360.0 / 128 if me[1] & 0x08 else None
        out.update(kind="surface", gs=gs, track=track, odd=bool(me[2] & 0x04),
                   lat_cpr=((me[2] & 3) << 15) | (me[3] << 7) | (me[4] >> 1), lon_cpr=((me[4] & 1) << 16) | (me[5] << 8) | me[6])
    elif tc == 19:
        sub = me[0] & 7
        out.update(kind="vel", subtype=sub)
        vr_raw = ((me[4] & 7) << 6) | (me[5] >> 2)
        out["vrate"] = None if vr_raw == 0 else (vr_raw - 1) * 64 * (-1 if me[4] & 8 else 1)
        if sub in (1, 2):
            ew = (((me[1] & 3) << 8) | me[2])
            ns = (((me[3] & 0x7F) << 3) | (me[4] >> 5))
            if ew and ns:
                ew = (ew - 1) * (-1 if me[1] & 4 else 1)
                ns = (ns - 1) * (-1 if me[3] & 0x80 else 1)
                k = 4 if sub == 2 else 1
                out["gs"] = math.hypot(ew, ns) * k
                out["track"] = (math.degrees(math.atan2(ew, ns)) + 360) % 360
        elif sub in (3, 4):
            if me[1] & 4:
                out["track"] = (((me[1] & 3) << 8) | me[2]) * 360.0 / 1024
            asp = ((me[3] & 0x7F) << 3) | (me[4] >> 5)
            if asp:
                out["tas" if not me[3] & 0x80 else "ias"] = (asp - 1) * (4 if sub == 4 else 1)
    elif tc == 28 and (me[0] & 7) == 1:
        state = me[1] >> 5
        out.update(kind="status", emergency=state)


def _surface_speed(mov: int) -> float | None:
    if mov == 0 or mov > 124:
        return None
    if mov == 1:
        return 0.0
    tbl = [(2, 8, 0.125, 0.125), (9, 12, 0.25, 1.0), (13, 38, 0.5, 2.0), (39, 93, 1.0, 15.0), (94, 108, 2.0, 70.0),
           (109, 123, 5.0, 100.0), (124, 124, 0.0, 175.0)]
    for lo, hi, step, base in tbl:
        if lo <= mov <= hi:
            return base + (mov - lo) * step
    return None
