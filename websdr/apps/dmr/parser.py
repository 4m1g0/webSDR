"""DMR messages (ETSI TS 102 361-1/-2/-3/-4): pure functions from decoded bytes to dictionaries.

What the standard does not define for the received opcode and manufacturer (FID) is reported as hexadecimal, never guessed.  Field
layouts were checked against ok-dmrlib (OK-DMR), dsd-fme and MMDVMHost; see docs/dmr.md.
"""
from __future__ import annotations

import unicodedata

from . import coding as C

FID_NAMES = {0x00: "ETSI", 0x04: "Flyde Micro", 0x05: "PROD-EL", 0x06: "Trident", 0x07: "Radiodata", 0x08: "Hytera", 0x09: "Aselsan",
             0x0A: "Kirisun", 0x0B: "DMR Association", 0x10: "Motorola", 0x13: "EMC", 0x1C: "EMC", 0x20: "JVC Kenwood",
             0x33: "Radio Activity", 0x3C: "Radio Activity", 0x58: "Tait", 0x68: "Hytera", 0x77: "Vertex Standard"}
DT_NAMES = ["PI header", "voice LC header", "terminator with LC", "CSBK", "MBC header", "MBC continuation", "data header", "rate 1/2 data",
            "rate 3/4 data", "idle", "rate 1 data", "unified single block data"]
ALL_MS = 0xFFFFFF


def u24(b: bytes, i: int) -> int:
    return b[i] << 16 | b[i + 1] << 8 | b[i + 2]


def clean(s: str) -> str:
    """Text from the air without control, format or private characters."""
    return "".join(c if unicodedata.category(c)[0] != "C" else " " for c in s).strip()


def fid_name(fid: int) -> str:
    return FID_NAMES.get(fid, f"FID 0x{fid:02X}")


# ------------------------------------------------------------------ link control

def service_options(so: int) -> dict:
    return {"emergency": bool(so & 0x80), "encrypted": bool(so & 0x40), "broadcast": bool(so & 0x08), "ovcm": bool(so & 0x04),
            "priority": so & 3}


def parse_lc(lc: bytes) -> dict:
    """Full link control, 9 bytes.  ``type``: voice, alias, gps, data_terminator, protected or unknown."""
    flco, fid = lc[0] & 0x3F, lc[1]
    d = {"flco": flco, "fid": fid, "hex": lc.hex()}
    if lc[0] & 0x80:
        return {**d, "type": "protected"}
    if flco in (0, 3) and fid in (0, 0x10, 0x68):                      # group / unit to unit voice channel user
        return {**d, "type": "voice", "group": flco == 0, "dst": u24(lc, 3), "src": u24(lc, 6), **service_options(lc[2])}
    if fid == 0 and 4 <= flco <= 7:
        return {**d, "type": "alias", "block": flco - 4, "data": lc[2:9]}
    if fid == 0 and flco == 8:
        return {**d, "type": "gps", **parse_gps(lc)}
    if fid == 0 and flco == 0x30:
        return {**d, "type": "data_terminator", "dst": u24(lc, 2), "src": u24(lc, 5)}
    return {**d, "type": "unknown"}


def parse_gps(lc: bytes) -> dict:
    v = int.from_bytes(lc, "big")
    err, lon, lat = v >> 49 & 7, v >> 24 & 0x1FFFFFF, v & 0xFFFFFF
    lon -= (lon >> 24) << 25
    lat -= (lat >> 23) << 24
    return {"lat": round(lat * 180 / 2 ** 24, 6), "lon": round(lon * 360 / 2 ** 25, 6),
            "error_m": 2 * 10 ** err if err < 6 else None}


class AliasAssembler:
    """Talker alias from its header (block 0) and up to three more blocks, in any order."""

    ENC = ("7-bit", "latin-1", "utf-8", "utf-16-be")

    def __init__(self) -> None:
        self.blocks: dict[int, bytes] = {}

    def feed(self, block: int, data: bytes) -> str | None:
        """Add 7 bytes; returns the text once all of it has arrived."""
        if self.blocks.get(block, data) != data:                       # another alias (a new talker)
            self.blocks.clear()
        self.blocks[block] = data
        head = self.blocks.get(0)
        if head is None:
            return None
        fmt, n = head[0] >> 6, head[0] >> 1 & 31
        nbits = n * (7, 8, 8, 16)[fmt]
        first = 49 if fmt == 0 else 48
        need = 1 + max(0, -(-(nbits - first) // 56))
        if n == 0 or need > 4 or any(i not in self.blocks for i in range(need)):
            return None
        raw = b"".join(self.blocks[i] for i in range(need))
        if fmt == 0:                                                   # 7-bit characters start at the last bit of the first byte
            v = C.bits(raw)[7:7 + nbits].reshape(n, 7) @ [64, 32, 16, 8, 4, 2, 1]
            text = "".join(map(chr, v.tolist()))
        else:
            text = raw[1:1 + nbits // 8].decode(self.ENC[fmt], "replace")
        return clean(text.split("\0")[0]) or None


# ------------------------------------------------------------------ privacy indicator header

PI_ALGS = {0x21: "RC4", 0x24: "AES-128", 0x25: "AES-256"}


def parse_pi(p: bytes) -> dict:
    d = {"alg": p[0], "fid": p[1], "hex": p[:10].hex()}
    if p[1] == 0x10:                                                   # the layout of the DMR Association radios
        d.update(alg_name=PI_ALGS.get(p[0], f"0x{p[0]:02X}"), key_id=p[2], dst=u24(p, 7))
    return d


# ------------------------------------------------------------------ control signalling blocks

GRANTS = {0x30: ("PV_GRANT", "private voice", False), 0x31: ("TV_GRANT", "talkgroup voice", True),
          0x32: ("BTV_GRANT", "broadcast talkgroup voice", True), 0x33: ("PD_GRANT", "private data", False),
          0x34: ("TD_GRANT", "talkgroup data", True), 0x35: ("PV_GRANT_DX", "duplex private voice", False),
          0x36: ("PD_GRANT_DX", "duplex private data", False), 0x37: ("PD_GRANT_MI", "private data, multi-item", False),
          0x38: ("TD_GRANT_MI", "talkgroup data, multi-item", True)}
CSBK_NAMES = {0x04: "UU_V_Req (unit to unit voice request)", 0x05: "UU_Ans_Rsp (unit to unit answer)", 0x07: "CT_CSBK (channel timing)",
              0x19: "C_ALOHA", 0x1A: "C_UDTHD", 0x1B: "C_UDTHU", 0x1C: "C_AHOY", 0x1E: "C_ACKVIT", 0x1F: "C_RAND",
              0x20: "C_ACKD", 0x21: "C_ACKU", 0x22: "P_ACKD", 0x23: "P_ACKU", 0x24: "C_DGNAHD", 0x25: "C_DGNAHU",
              0x26: "NACK_Rsp", 0x28: "C_BCAST", 0x2A: "P_MAINT", 0x2E: "P_CLEAR", 0x2F: "P_PROTECT", 0x39: "C_MOVE",
              0x3D: "Preamble"}
ANNOUNCEMENTS = ["announce/withdraw control channel", "call timers", "vote now", "local time", "mass registration",
                 "channel/frequency plan", "adjacent site", "general site parameters"]
NETWORKS = (("tiny", 9, 3), ("small", 7, 5), ("large", 4, 8), ("huge", 2, 10))


def system_code(v: int) -> dict:
    """14-bit system identity code (network model, network, site) as sent."""
    name, _, s = NETWORKS[v >> 12]
    return {"syscode": f"{v:04X}", "model": name, "net": (v & 0xFFF) >> s, "site": v & ((1 << s) - 1)}


def parse_csbk(p: bytes, ms: bool = False, ext: bytes = b"") -> dict:
    """CSBK or MBC header (its first 10 bytes); ``ms``: sent by a mobile; ``ext``: first MBC continuation block."""
    op, fid = p[0] & 0x3F, p[1]
    d = {"op": op, "fid": fid, "hex": p[:10].hex(), "name": f"CSBK 0x{op:02X}", "text": ""}
    if p[0] & 0x40:
        return {**d, "name": f"Protected CSBK 0x{op:02X}", "text": d["hex"]}
    if fid:
        return {**d, "name": f"CSBK 0x{op:02X} {fid_name(fid)}", "text": d["hex"]}
    a, b = u24(p, 4), u24(p, 7)
    if op == 0x38 and ms:
        return {**d, "name": "BS_Dwn_Act", "src": b, "text": f"{b} wakes up the repeater {a}"}
    if op in GRANTS:
        name, what, group = GRANTS[op]
        ch, ts = p[2] << 4 | p[3] >> 4, (p[3] >> 3 & 1) + 1
        d.update(name=name, group=group, dst=a, src=b, channel=ch, ts=ts, emergency=bool(p[3] & 2))
        where = f"channel {ch}"
        if ch == 0xFFF:
            where = "channel given in the next block"
            f = _absolute_channel(ext) if ext else None
            if f:
                d["rx_hz"] = f
                where = f"{f / 1e6:.6f} MHz"
        d["text"] = f"{what}: {'TG ' if group else ''}{a} from {b}, {where}, slot {ts}" + (", EMERGENCY" if d["emergency"] else "")
        return d
    if op not in CSBK_NAMES:
        return {**d, "text": d["hex"]}
    d["name"] = CSBK_NAMES[op].split(" (")[0]
    if op == 0x3D:
        what = "data" if p[2] & 0x80 else "CSBK"
        return {**d, "group": bool(p[2] & 0x40), "dst": a, "src": b, "blocks": p[3],
                "text": f"{what} for {'TG ' if p[2] & 0x40 else ''}{a} from {b} follows, {p[3]} blocks to go"}
    if op == 0x04:
        return {**d, "group": False, "dst": a, "src": b, "text": f"{b} asks {a} for a voice call"}
    if op == 0x05:
        ans = {0x20: "proceed", 0x21: "deny"}.get(p[3], f"0x{p[3]:02X}")
        return {**d, "group": False, "dst": a, "src": b, "text": f"{b} answers {a}: {ans}"}
    if op == 0x26:
        return {**d, "group": False, "dst": b, "src": a, "text": f"{a} refuses {b}: service 0x{p[2] & 0x3F:02X}, reason 0x{p[3]:02X}"}
    if op == 0x19:
        s = system_code((p[5] << 8 | p[6]) >> 2)
        reg = bool(p[4] & 0x10)
        return {**d, **s, "registration": reg,
                "text": f"control channel of a {s['model']} network {s['net']}, site {s['site']} (code {s['syscode']})"
                        + (", registration required" if reg else "") + (f", for {b}" if b else "")}
    if op == 0x28:
        kind = p[2] >> 3
        s = system_code((p[5] << 8 | p[6]) >> 2)
        what = ANNOUNCEMENTS[kind] if kind < len(ANNOUNCEMENTS) else f"type 0x{kind:02X}"
        return {**d, **s, "announcement": kind, "text": f"{what}, {s['model']} network {s['net']}, site {s['site']}, data {d['hex'][4:]}"}
    return {**d, "text": f"data {d['hex'][4:]}"}


def _absolute_channel(e: bytes) -> int | None:
    """Receive frequency (Hz) of the mobile in the CG_AP continuation block of a channel grant."""
    v = C.bits(e[:10])
    if C.to_int(v[16:20]):
        return None
    mhz, step = C.to_int(v[57:67]), C.to_int(v[67:80])
    return mhz * 1_000_000 + step * 125 if mhz else None


# ------------------------------------------------------------------ short LC (CACH)

ACTIVITIES = {0: "idle", 2: "group CSBK", 3: "individual CSBK", 8: "group voice", 9: "individual voice", 10: "individual data",
              11: "group data", 12: "group emergency", 13: "individual emergency"}


def parse_short_lc(b) -> dict:
    """28 bits."""
    v = C.to_int(b)
    op = v >> 24
    d = {"slco": op, "hex": f"{v:07X}"}
    if op == 0:
        return {**d, "type": "null", "text": "nothing"}
    if op == 1:
        ts = [ACTIVITIES.get(v >> 20 & 15, f"0x{v >> 20 & 15:X}"), ACTIVITIES.get(v >> 16 & 15, f"0x{v >> 16 & 15:X}")]
        h = [v >> 8 & 0xFF, v & 0xFF]
        return {**d, "type": "activity", "activity": ts, "hash": h, "text": f"slot 1 {ts[0]}, slot 2 {ts[1]}"}
    if op in (2, 3):
        s = system_code(v >> 10 & 0x3FFF)
        return {**d, "type": "system", **s,
                "text": f"{'control' if op == 2 else 'payload'} channel, {s['model']} network {s['net']}, site {s['site']} ({s['syscode']})"}
    return {**d, "type": "unknown", "text": f"SLCO 0x{op:X}: {v:07X}"}


# ------------------------------------------------------------------ data headers and packets

SAPS = {0: "unified data transport", 2: "TCP/IP compressed", 3: "UDP/IP compressed", 4: "IP packet", 5: "ARP", 9: "proprietary",
        10: "short data"}
DPF_NAMES = {0: "unified data transport", 1: "response", 2: "unconfirmed data", 3: "confirmed data", 13: "short data, defined",
             14: "short data, raw or status", 15: "proprietary"}
DD_FORMATS = {0: "binary", 1: "BCD", 2: "7-bit", **{2 + i: f"iso8859-{i}" for i in range(1, 12)}, 14: "iso8859-13", 15: "iso8859-14",
              16: "iso8859-15", 17: "iso8859-16", 18: "utf-8", 19: "utf-16", 20: "utf-16-be", 21: "utf-16-le", 22: "utf-32",
              23: "utf-32-be", 24: "utf-32-le"}


def parse_data_header(p: bytes) -> dict:
    dpf, sap = p[0] & 15, p[1] >> 4
    d = {"dpf": dpf, "name": DPF_NAMES.get(dpf, f"packet format 0x{dpf:X}"), "hex": p[:10].hex(), "blocks": 0, "confirmed": False, "pad": 0}
    if dpf == 15:
        return {**d, "fid": p[1]}
    if dpf not in DPF_NAMES:
        return d
    d.update(group=bool(p[0] & 0x80), ack=bool(p[0] & 0x40), sap=sap, dst=u24(p, 2), src=u24(p, 5))
    if dpf in (2, 3):
        d.update(blocks=p[8] & 0x7F, pad=(p[0] & 0x10) | p[1] & 15, confirmed=dpf == 3)
    elif dpf == 1:
        d.update(blocks=p[8] & 0x7F, status=p[9])
    elif dpf in (13, 14):
        d.update(blocks=(p[0] & 0x30) | p[1] & 15, confirmed=d["ack"])
        if dpf == 13:
            d.update(dd=p[8] >> 2, pad=p[9] // 8)
        else:
            d.update(raw_status=(p[8] << 8 | p[9]) & 0x3FF)
    else:
        d.update(blocks=(p[8] & 3) + 1, udt_format=p[1] & 15, udt_op=p[9] & 0x3F)
    return d


def _printable(s: str) -> bool:
    s = s.rstrip("\0")
    return bool(s) and all(c in "\r\n\t" or unicodedata.category(c)[0] != "C" for c in s)


def _utf16(data: bytes, enc: str) -> str | None:
    if len(data) < 2 or len(data) % 2:
        return None
    try:
        s = data.decode(enc)
    except UnicodeDecodeError:
        return None
    return s.rstrip("\0") if _printable(s) else None


def parse_tms(d: bytes) -> dict | None:
    """Motorola text messaging service PDU: 16-bit length, header, address, sequence number / encoding, UTF-16LE text."""
    if len(d) < 4 or (d[0] << 8 | d[1]) + 2 != len(d):
        return None
    i = 4 + d[3]
    if d[2] & 0x1F == 0x1F:
        return {"kind": "ack"}
    if d[2] & 0x1F or i >= len(d):                                     # a control message, or nothing left
        return None
    more, enc = d[2] >> 7, 4
    if more:
        more, i = d[i] >> 7, i + 1
        if more and i < len(d):
            enc, i = d[i] & 0x1F, i + 1
    t = _utf16(d[i:], "utf-16-le") if enc == 4 else None
    return {"kind": "text", "text": t} if t else None


def parse_packet(h: dict, d: bytes) -> dict:
    """User data of a complete packet (padding and CRC removed) -> {format, text?, detail}."""
    raw = {"format": f"{SAPS.get(h.get('sap'), 'data')}, {len(d)} bytes", "detail": d[:200].hex()}
    sap, dpf = h.get("sap"), h["dpf"]
    if dpf == 13:
        fmt = DD_FORMATS.get(h["dd"], f"format 0x{h['dd']:02X}")
        raw["format"] = f"short data ({fmt}), {len(d)} bytes"
        if h["dd"] == 1 and d[:2] == b"\0\1" and (t := _utf16(d[2:], "utf-16-le")):
            return {"format": "short text (UTF-16LE in a BCD packet)", "text": clean(t), "detail": raw["detail"]}
        if h["dd"] == 2:
            n = len(d) * 8 // 7
            s = "".join(map(chr, (C.bits(d)[:7 * n].reshape(n, 7) @ [64, 32, 16, 8, 4, 2, 1]).tolist()))
        elif h["dd"] > 2 and h["dd"] in DD_FORMATS:
            try:
                s = d.decode(fmt)
            except (UnicodeDecodeError, LookupError):
                return raw
        else:
            return raw
        return {"format": f"short text ({fmt})", "text": clean(s), "detail": raw["detail"]} if _printable(s) else raw
    if dpf not in (2, 3):
        return raw
    body = port = None
    if sap == 4 and len(d) >= 28 and d[0] >> 4 == 4 and d[9] == 17:     # IPv4 + UDP
        i = (d[0] & 15) * 4
        if len(d) >= i + 8 and not (d[6] & 0x3F or d[7]):
            port, n = d[i + 2] << 8 | d[i + 3], d[i + 4] << 8 | d[i + 5]
            body = d[i + 8:i + n]
            raw["format"] = f"UDP port {port}, {len(body)} bytes"
    elif sap == 3 and len(d) >= 5 and not (d[3] | d[4]) & 0x80:         # compressed UDP/IP header
        s, t, i = d[3] & 0x7F, d[4] & 0x7F, 5
        i += 0 if s else 2
        if not t:
            port, i = d[i] << 8 | d[i + 1] if len(d) > i + 1 else 0, i + 2
        elif t in (1, 2):
            port = {1: 5016, 2: 5017}[t]
        body = d[i:]
        raw["format"] = f"UDP {f'port {port}' if port else f'port index {t}'}, {len(body)} bytes"
        if port is None and (m := parse_tms(body)):                     # a vendor's port index: believed when the PDU length matches
            port = 4007
    if body and port == 4007 and (m := parse_tms(body)):
        if m["kind"] == "ack":
            return {"format": "text message acknowledged (TMS)", "detail": raw["detail"]}
        return {"format": "text message (TMS)", "text": clean(m["text"]), "detail": raw["detail"]}
    if body and port == 5016 and (t := _utf16(body, "utf-16-be")):
        return {"format": "text message (UTF-16BE)", "text": clean(t), "detail": raw["detail"]}
    return raw
