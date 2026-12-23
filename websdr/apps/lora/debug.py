"""LoRa debug helpers: PHY stage breakdown, "decode with other settings", auto-try sweep, per-packet diagnostics and the
layered (PHY -> LoRaWAN / Meshtastic MAC -> payload) analysis used by the Debug panel.

Pure functions on plain dicts (numpy only where noted); no aiohttp import. See docs/lora-debug.md.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from . import lorawan, meshtastic, phy

NETWORKS = {0x34: "LoRaWAN (public)", 0x12: "private / default (SX127x)", 0x2B: "Meshtastic", 0x14: "LoRaWAN (Class B private?)"}
SYNC_CHOICES = [{"value": 0x12, "label": "0x12 private"}, {"value": 0x34, "label": "0x34 LoRaWAN public"},
                {"value": 0x2B, "label": "0x2B Meshtastic"}]


def network_from_sync(sw: Optional[int]) -> dict:
    """Network type guessed from the two sync-word symbols (values are 8 * high nibble and 8 * low nibble)."""
    if sw is None:
        return {"sync_word": None, "network": "unknown", "label": "unreadable sync word", "symbols": None}
    net = {0x34: "lorawan", 0x12: "private", 0x2B: "meshtastic"}.get(sw, "other")
    return {"sync_word": sw, "network": net, "label": NETWORKS.get(sw, "unknown sync word 0x%02X" % sw),
            "symbols": [(sw >> 4) * 8, (sw & 15) * 8]}


# ================================================================================================ PHY stages
def decode_stages(symbols, sf: int, bw: float, ldro=None, implicit=None) -> dict:
    """Every PHY decoding stage for the UI: raw symbol -> Gray word -> deinterleaved codeword -> nibble -> byte.

    Returns ``{"blocks": [...], "bytes_whitened": hex, "bytes_dewhitened": hex, ...}``; each block has ``symbols``,
    ``gray`` (after the -1 offset, /4 for reduced rate blocks and Gray encode), ``codewords`` (bit strings, first
    transmitted bit first), ``nibbles``, ``status`` (0 ok, 1 corrected, 2 uncorrectable).
    """
    symbols = [int(s) for s in symbols]
    if not 7 <= sf <= 12 or len(symbols) < 8:
        return {"blocks": [], "error": "need SF7..12 and at least 8 symbols"}
    if ldro is None:
        ldro = phy.auto_ldro(sf, bw)
    N = 1 << sf
    dec = phy.decode_packet(symbols, sf, bw, ldro, implicit)
    cr = dec["cr"] if dec["header_ok"] else (implicit or {}).get("cr", 1)
    blocks = []
    pos = 0
    nib_all = []
    for bi in range(1 + max(0, (len(symbols) - 8) // (4 + cr))):
        first = bi == 0
        cr_app = 4 if first else cr
        reduced = True if first else bool(ldro)
        n = 8 if first else 4 + cr
        blk = symbols[pos:pos + n]
        if len(blk) < n:
            break
        rows = phy._deinterleave_block(blk, 4 + cr_app, sf, reduced)
        gray = []
        for s in blk:
            v = (s - 1) % N
            if reduced:
                v >>= 2
            gray.append(v ^ (v >> 1))
        nibs, status = [], []
        for cw in rows:
            nb, st = phy.hamming_decode(cw, cr_app)
            nibs.append(nb)
            status.append(st)
        blocks.append({"index": bi, "kind": "header" if first else "payload", "cr": cr_app, "reduced_rate": reduced,
                       "symbols": blk, "gray": gray, "codewords": [format(r, "0%db" % (4 + cr_app)) for r in rows],
                       "nibbles": nibs, "status": status})
        nib_all += nibs
        pos += n
    return {"blocks": blocks, "ldro": bool(ldro), "cr": cr, "decoded": dec, "n_symbols": len(symbols)}


# ================================================================================================ decode with other settings
def decode_with(symbols, sf: int, bw: float, *, explicit: bool = True, length: Optional[int] = None, cr: int = 1,
                crc: bool = True, ldro: Optional[bool] = None) -> Optional[dict]:
    imp = None if explicit else {"length": int(length or 0), "cr": int(cr), "crc": bool(crc)}
    if imp is not None and not imp["length"]:
        return None
    return phy.decode_packet(symbols, sf, bw, ldro, imp)


def _score(dec: Optional[dict]) -> int:
    if not dec or not dec.get("header_ok"):
        return 0
    s = 10
    if dec.get("crc_ok") is True:
        s += 100
    elif dec.get("crc_ok") is False:
        return 5
    if dec.get("uncorrectable"):
        s -= 5
    p = bytes.fromhex(dec.get("payload_hex") or "")
    if dec.get("crc_present") is False:
        s -= 5
    if p and lorawan.parse_frame(p) is not None:
        s += 20
    if len(p) >= 16 and meshtastic.parse_header(p) is not None and dec.get("explicit"):
        pass
    return s


def auto_try_symbols(symbols, sf: int, bw: float, limit: int = 12) -> list:
    """Sweep header mode / CR / CRC / LDRO on recorded symbols. Valid-CRC combinations come first."""
    symbols = [int(s) for s in symbols]
    out, seen = [], set()
    for ldro in (None, False, True):
        eff = phy.auto_ldro(sf, bw) if ldro is None else ldro
        if ("x", eff) not in seen:
            seen.add(("x", eff))
            d = phy.decode_packet(symbols, sf, bw, eff, None)
            if d:
                out.append({"label": "explicit header, LDRO %s" % ("on" if eff else "off"),
                            "params": {"explicit": True, "ldro": eff}, "decoded": d, "score": _score(d),
                            "default": ldro is None})
    for eff in sorted({phy.auto_ldro(sf, bw), not phy.auto_ldro(sf, bw)}):
        for cr in (1, 2, 3, 4):
            for crc in (True, False):
                for length in range(1, 256):
                    if phy.n_frame_symbols(sf, length, cr, crc, False, eff, bw) != len(symbols):
                        continue
                    d = phy.decode_packet(symbols, sf, bw, eff, {"length": length, "cr": cr, "crc": crc})
                    if d:
                        out.append({"label": "implicit header len %d, CR 4/%d, CRC %s, LDRO %s" % (
                            length, 4 + cr, "on" if crc else "off", "on" if eff else "off"),
                            "params": {"explicit": False, "length": length, "cr": cr, "crc": crc, "ldro": eff},
                            "decoded": d, "score": _score(d) - (1 if not crc else 0), "default": False})
    out.sort(key=lambda r: -r["score"])
    for r in out:
        r["valid_crc"] = r["decoded"].get("crc_ok") is True
    return out[:limit]


def _tail_noise(iq: np.ndarray, n: int, ns: int) -> np.ndarray:
    ref = iq[:max(ns, 16)]
    sd = float(np.sqrt(np.mean(np.abs(ref) ** 2))) if len(ref) else 1e-3
    rng = np.random.default_rng(1)
    return ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * sd / np.sqrt(2)).astype(np.complex64)


def redetect(iq, fs: float, bw: float, sf: int, *, inverted: bool = False, ldro=None) -> Optional[dict]:
    """Run a fresh detector on stored channel IQ with a forced SF / inverted IQ. Returns the packet event or None."""
    from .dsp import Detector
    x = np.asarray(iq, np.complex64)
    if inverted:
        x = np.conj(x)
    ns = int(round((1 << sf) * fs / bw))
    x = np.concatenate([x, _tail_noise(x, 24 * ns, 2 * ns)])
    det = Detector(bw, fs, sf_candidates=[sf], t0=0.0)
    det.ldro = ldro
    evs = det.process(x)
    return max(evs, key=lambda e: len(e["symbols"])) if evs else None


def auto_try_iq(iq, fs: float, bw: float, sfs=range(7, 13), limit: int = 12) -> list:
    """Sweep SF x normal/inverted IQ on stored channel IQ, then the coding options on the symbols found."""
    res = []
    for inv in (False, True):
        for sf in sfs:
            ev = redetect(iq, fs, bw, sf, inverted=inv)
            if ev is None:
                continue
            for r in auto_try_symbols(ev["symbols"], sf, bw, 3):
                r = dict(r)
                r.update(sf=sf, inverted=inv, sync_word=ev.get("sync_word"), snr_db=ev.get("snr_db"),
                         label=("SF%d, %s IQ, " % (sf, "inverted" if inv else "normal")) + r["label"])
                res.append(r)
    res.sort(key=lambda r: -r["score"])
    return res[:limit]


# ================================================================================================ diagnostics
def symbol_margins(spec_u8: Optional[np.ndarray]) -> list:
    """Per symbol: peak (255) minus the strongest bin outside +-1 around it (0..255). Low = ambiguous symbol."""
    if spec_u8 is None or not len(spec_u8):
        return []
    m = np.asarray(spec_u8, np.int32)
    k = m.argmax(axis=1)
    n = m.shape[1]
    out = []
    for r, kk in zip(m, k):
        idx = [(kk + d) % n for d in (-1, 0, 1)]
        o = r.copy()
        o[idx] = 0
        out.append(int(r[kk] - o.max()))
    return out


def phy_diagnostics(pk: dict, spec_u8: Optional[np.ndarray] = None, stages: Optional[dict] = None) -> dict:
    sf, bw = pk.get("sf"), pk.get("bw")
    dec = pk.get("decoded") or {}
    net = network_from_sync(pk.get("sync_word"))
    d = {"snr_db": pk.get("snr_db"), "rssi_dbfs": pk.get("rssi_dbfs"), "cfo_hz": pk.get("cfo_hz"),
         "preamble_upchirps": pk.get("preamble_syms"), "sync": net,
         "header_checksum_ok": dec.get("header_checksum_ok"), "header_ok": dec.get("header_ok"),
         "crc_ok": dec.get("crc_ok"), "crc_rx": dec.get("crc_rx"), "crc_calc": dec.get("crc_calc"),
         "corrected": dec.get("corrected"), "uncorrectable": dec.get("uncorrectable"), "ldro": dec.get("ldro"),
         "n_symbols": len(pk.get("symbols") or []), "n_symbols_expected": dec.get("n_symbols"),
         "truncated": dec.get("truncated")}
    if pk.get("cfo_hz") is not None and pk.get("freq_hz"):
        d["cfo_ppm"] = pk["cfo_hz"] / pk["freq_hz"] * 1e6
    if pk.get("tau_bins") is not None and bw:
        d["sto_us"] = pk["tau_bins"] / bw * 1e6
        d["sto_bins"] = pk["tau_bins"]
    if pk.get("timing_rate") is not None and sf:
        d["sfo_ppm"] = pk["timing_rate"] / (1 << sf) * 1e6
    mg = symbol_margins(spec_u8)
    hints = []
    bad_idx = set()
    if stages:
        for b in stages.get("blocks", []):
            if any(s == 2 for s in b["status"]):
                bad_idx.update(range(sum(len(x["symbols"]) for x in stages["blocks"][:b["index"]]),
                                     sum(len(x["symbols"]) for x in stages["blocks"][:b["index"] + 1])))
    syms = pk.get("symbols") or []
    for i, s in enumerate(syms):
        h = []
        if i < len(mg) and mg[i] < 60:
            h.append("weak/ambiguous peak (margin %d/255)" % mg[i])
        if i in bad_idx:
            h.append("Hamming block with uncorrectable codeword")
        if h:
            hints.append({"index": i, "value": s, "hints": h})
    d["symbol_margins"] = mg
    d["symbol_hints"] = hints[:80]
    return d


# ================================================================================================ byte field maps
def lorawan_fields(f: dict) -> list:
    n = f["len"]
    F = lambda a, b, name, cls: {"start": a, "end": b, "name": name, "cls": cls}
    out = [F(0, 1, "MHDR", "mac")]
    if f["mtype_id"] == 0:
        return out + [F(1, 9, "JoinEUI", "addr"), F(9, 17, "DevEUI", "addr"), F(17, 19, "DevNonce", "ctr"), F(19, 23, "MIC", "mic")]
    if f["mtype_id"] == 1:
        return out + [F(1, n - 4, "encrypted join-accept body", "enc"), F(n - 4, n, "MIC (encrypted)", "mic")]
    if "devaddr" not in f:
        return out + [F(1, n, "payload", "pl")]
    fo = len(f["fopts_hex"]) // 2
    out += [F(1, 5, "DevAddr", "addr"), F(5, 6, "FCtrl", "mac"), F(6, 8, "FCnt", "ctr")]
    if fo:
        out.append(F(8, 8 + fo, "FOpts", "mac"))
    p = 8 + fo
    if f.get("has_fport"):
        out.append(F(p, p + 1, "FPort", "mac"))
        if p + 1 < n - 4:
            out.append(F(p + 1, n - 4, "FRMPayload", "pl"))
    return out + [F(n - 4, n, "MIC", "mic")]


def meshtastic_fields(n: int) -> list:
    F = lambda a, b, name, cls: {"start": a, "end": b, "name": name, "cls": cls}
    out = [F(0, 4, "dest", "addr"), F(4, 8, "sender", "addr"), F(8, 12, "packet id", "ctr"), F(12, 13, "flags", "mac"),
           F(13, 14, "channel hash", "mac"), F(14, 15, "next hop", "mac"), F(15, 16, "relay node", "mac")]
    if n > 16:
        out.append(F(16, n, "encrypted Data", "enc"))
    return out


# ================================================================================================ layered analysis
def analyse(pk: dict, *, keys=None, tracker=None, mesh_channels=None, mesh_view=None, spec_u8=None,
            update: bool = True, ignore_crc: bool = False, with_stages: bool = False) -> dict:
    """Layered breakdown of one packet event (``pk`` as stored by the LoRa app)."""
    dec = pk.get("decoded") or {}
    stages = decode_stages(pk["symbols"], pk["sf"], pk["bw"]) if (with_stages and pk.get("symbols")
                                                                  and 7 <= pk["sf"] <= 12) else None
    out = {"phy": phy_diagnostics(pk, spec_u8, stages if stages else (
        decode_stages(pk["symbols"], pk["sf"], pk["bw"]) if pk.get("symbols") and 7 <= pk["sf"] <= 12 else None)),
        "network": "unknown", "layers": []}
    if stages:
        out["stages"] = {k: v for k, v in stages.items() if k != "decoded"}
    sw = pk.get("sync_word")
    ph = network_from_sync(sw)
    out["sync"] = ph
    payload = bytes.fromhex(dec.get("payload_hex") or "")
    out["payload_hex"] = payload.hex()
    usable = bool(payload) and dec.get("header_ok") and (dec.get("crc_ok") is not False or ignore_crc)
    out["usable"] = bool(usable)
    if not usable:
        out["note"] = "no valid payload to parse (header invalid or CRC failed); use auto-try or enable 'parse despite CRC'"
        return out
    freq, sf, bw = pk.get("freq_hz"), pk.get("sf"), pk.get("bw")
    mesh = lw = None
    if sw in (0x2B,) or sw is None or sw not in (0x34,):
        mesh = meshtastic.parse(payload, mesh_channels) if len(payload) >= 16 else None
    if sw != 0x2B:
        lw = lorawan.parse(payload, keys=keys, tracker=tracker, freq_hz=freq, sf=sf, bw=bw, update_tracker=update)
    if lw is not None and (mesh is None or not mesh["decrypted"]):
        out["network"] = "lorawan"
        out["lorawan"] = _jsonable(lw)
        out["fields"] = lorawan_fields(lw)
        out["summary"] = "LoRaWAN %s %s FCnt %s" % (lw["mtype"], lw.get("devaddr", ""), lw.get("fcnt32", ""))
        out["layers"] = ["PHY", "LoRaWAN MAC", "FRMPayload"]
    elif mesh is not None and (mesh["decrypted"] or sw == 0x2B):
        out["network"] = "meshtastic"
        out["meshtastic"] = _jsonable(mesh)
        out["fields"] = meshtastic_fields(len(payload))
        h = mesh["header"]
        out["summary"] = "Meshtastic %s -> %s %s" % (h["sender_str"], h["dest_str"],
                                                    mesh["data"]["portnum_name"] if mesh.get("data") else "(encrypted)")
        out["layers"] = ["PHY", "Meshtastic header", "Data protobuf"]
        if mesh_view is not None and update and mesh["decrypted"]:
            mesh_view.update(mesh, pk.get("t", 0.0), pk.get("snr_db"))
    elif mesh is not None:
        out["meshtastic_probe"] = {"status": mesh["status"]}
    return out


def _jsonable(o):
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items() if not (isinstance(v, (bytes, bytearray)) and k.endswith("_bytes"))}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, (bytes, bytearray)):
        return bytes(o).hex()
    return o


# ================================================================================================ export
def to_cu8(iq) -> bytes:
    x = np.asarray(iq, np.complex64)
    if not len(x):
        return b""
    peak = float(np.max(np.abs(np.concatenate([x.real, x.imag])))) or 1.0
    s = 127.0 / peak
    u = np.empty(2 * len(x), np.uint8)
    u[0::2] = np.clip(np.round(x.real * s + 127.5), 0, 255)
    u[1::2] = np.clip(np.round(x.imag * s + 127.5), 0, 255)
    return u.tobytes()
