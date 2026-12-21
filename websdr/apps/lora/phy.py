"""LoRa PHY coding chain (symbols <-> bytes): gray, interleaver, Hamming, whitening, header, CRC16, LDRO.

Validation status (read this before trusting a decode)
------------------------------------------------------
The chain below was written from the open gr-lora_sdr implementation (tapparelj/gr-lora_sdr, lib/*_impl.cc,
which interoperates with SX127x hardware) and cross-checked line by line against it:

* whitening sequence: LFSR seed 0xFF, x^8+x^6+x^5+x^4+1, 255 bytes; generated here and verified identical to the
  ``whitening_seq`` table of gr-lora_sdr. Only the payload bytes are whitened (not the header, not the CRC).
* header: 5 nibbles [len_hi, len_lo, (cr<<1)|crc, chk4, chk3..0], checksum formula copied from ``header_impl.cc``;
  always sent with the SF-2 reduced-rate block at CR 4/8.
* Hamming: codeword bit order [d0 d1 d2 d3 p0 p1 p2 p3], d0 = nibble LSB; p0=d0^d1^d2, p1=d1^d2^d3, p2=d0^d1^d3,
  p3=d0^d2^d3 (CR4/8 has even overall parity); CR4/5 is a single parity bit over the 4 data bits.
* interleaver: sf_app x (4+cr) diagonal interleaver, ``inter[i][j] = cw[(i-j-1) mod sf_app][i]``; reduced rate
  (header block and LDRO blocks) uses sf_app = sf-2 and symbols carry the data in the top sf-2 bits.
* gray: on-air bin = (inverse_gray(word) + 1) mod 2**sf, receiver: word = gray((bin-1) mod 2**sf [/4 if reduced]).
* CRC16: CCITT poly 0x1021, init 0, computed over payload[:-2], then XOR payload[-1] | payload[-2] << 8
  (the SX127x quirk as implemented in gr-lora_sdr); transmitted little endian after the payload, not whitened.
  CRC is undefined for payloads shorter than 2 bytes (crc_ok is None).

What could NOT be validated against a real over-the-air capture (no capture available here):
  * the CRC byte order and the "XOR the last two bytes" quirk (taken from gr-lora_sdr, not from a Semtech document);
  * the content of the two lowest bits of reduced-rate symbols as sent by real chips (the receiver ignores them);
  * implicit-header frames: the first 8 symbols are assumed to still be the SF-2 / CR4/8 block, as in gr-lora_sdr;
  * SF5/SF6 (different header handling on SX126x) are not supported by the decoder.
Everything is verified by encode->decode roundtrips (tests/test_lora_dsp.py), which proves self-consistency only.
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

LDRO_MAX_SYMBOL_MS = 16.0


def _whitening_sequence() -> bytes:
    out, st = bytearray(), 0xFF
    for _ in range(255):
        out.append(st)
        fb = ((st >> 7) ^ (st >> 5) ^ (st >> 4) ^ (st >> 3)) & 1
        st = ((st << 1) & 0xFF) | fb
    return bytes(out)


WHITENING = _whitening_sequence()


def crc16_ccitt(data: bytes, crc: int = 0) -> int:
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def payload_crc(payload: bytes) -> Optional[int]:
    """LoRa payload CRC (see module doc). None for payloads shorter than 2 bytes."""
    if len(payload) < 2:
        return None
    return crc16_ccitt(payload[:-2]) ^ payload[-1] ^ (payload[-2] << 8)


def auto_ldro(sf: int, bw: float) -> bool:
    return (2 ** sf) / float(bw) * 1000.0 > LDRO_MAX_SYMBOL_MS


# ------------------------------------------------------------------------------------------------ Hamming
def _parity_bits(n: int):
    d0, d1, d2, d3 = n & 1, (n >> 1) & 1, (n >> 2) & 1, (n >> 3) & 1
    return (d0 ^ d1 ^ d2, d1 ^ d2 ^ d3, d0 ^ d1 ^ d3, d0 ^ d2 ^ d3)


def hamming_encode(nibble: int, cr: int) -> int:
    """Codeword with 4+cr bits, first transmitted bit (d0) as the MSB."""
    d = [(nibble >> k) & 1 for k in range(4)]
    if cr == 1:
        bits = d + [d[0] ^ d[1] ^ d[2] ^ d[3]]
    else:
        bits = d + list(_parity_bits(nibble)[:cr])
    v = 0
    for b in bits:
        v = (v << 1) | b
    return v


_CODEWORDS = {cr: [hamming_encode(n, cr) for n in range(16)] for cr in (1, 2, 3, 4)}


def _build_decode_tables():
    tabs = {}
    for cr in (1, 2, 3, 4):
        cwl = 4 + cr
        cws = _CODEWORDS[cr]
        tab = []
        for w in range(1 << cwl):
            bits = [(w >> (cwl - 1 - i)) & 1 for i in range(cwl)]
            raw = bits[0] | (bits[1] << 1) | (bits[2] << 2) | (bits[3] << 3)
            if w in cws:
                tab.append((cws.index(w), 0))
                continue
            near = [n for n, c in enumerate(cws) if bin(c ^ w).count("1") == 1]
            if cr >= 3 and len(near) == 1:
                tab.append((near[0], 1))
            else:
                tab.append((raw, 2))               # detected but not correctable: keep raw data bits
        tabs[cr] = tab
    return tabs


_DECODE = _build_decode_tables()


def hamming_decode(cw: int, cr: int):
    """-> (nibble, status) with status 0 ok, 1 corrected, 2 error detected / uncorrectable."""
    return _DECODE[cr][cw]


# ------------------------------------------------------------------------------------------------ gray
def _inv_gray(x: int) -> int:
    r = x
    s = x >> 1
    while s:
        r ^= s
        s >>= 1
    return r


# ------------------------------------------------------------------------------------------------ header
def header_checksum(n0: int, n1: int, n2: int) -> int:
    b = lambda v, k: (v >> k) & 1
    c4 = b(n0, 3) ^ b(n0, 2) ^ b(n0, 1) ^ b(n0, 0)
    c3 = b(n0, 3) ^ b(n1, 3) ^ b(n1, 2) ^ b(n1, 1) ^ b(n2, 0)
    c2 = b(n0, 2) ^ b(n1, 3) ^ b(n1, 0) ^ b(n2, 3) ^ b(n2, 1)
    c1 = b(n0, 1) ^ b(n1, 2) ^ b(n1, 0) ^ b(n2, 2) ^ b(n2, 1) ^ b(n2, 0)
    c0 = b(n0, 0) ^ b(n1, 1) ^ b(n2, 3) ^ b(n2, 2) ^ b(n2, 1) ^ b(n2, 0)
    return (c4 << 4) | (c3 << 3) | (c2 << 2) | (c1 << 1) | c0


def make_header(length: int, cr: int, crc: bool):
    n0, n1, n2 = (length >> 4) & 0xF, length & 0xF, ((cr & 7) << 1) | int(bool(crc))
    chk = header_checksum(n0, n1, n2)
    return [n0, n1, n2, (chk >> 4) & 1, chk & 0xF]


# ------------------------------------------------------------------------------------------------ sizes / airtime
def n_frame_symbols(sf: int, length: int, cr: int = 1, crc: bool = True, explicit: bool = True,
                    ldro: Optional[bool] = None, bw: float = 125000.0) -> int:
    """Number of payload-part symbols (header + payload + crc), i.e. everything after the SFD."""
    if ldro is None:
        ldro = auto_ldro(sf, bw)
    nib = 2 * length + (4 if crc else 0) + (5 if explicit else 0)
    sf_app = sf - 2 if ldro else sf
    return 8 + max(math.ceil((nib - (sf - 2)) / sf_app) * (cr + 4), 0)


def airtime_ms(sf, bw, payload_len, cr=1, preamble=8, crc=True, explicit=True, ldro=None) -> float:
    """Time on air in ms (Semtech AN1200.13). ``cr`` is 1..4 for 4/5..4/8."""
    tsym = (2 ** sf) / float(bw) * 1000.0
    n = n_frame_symbols(sf, payload_len, cr, crc, explicit, ldro, bw)
    return (preamble + 4.25 + n) * tsym


# ------------------------------------------------------------------------------------------------ encoder
def _interleave_block(cws: Sequence[int], cw_len: int, sf: int, reduced: bool):
    sf_app = sf - 2 if reduced else sf
    bits = [[(cw >> (cw_len - 1 - i)) & 1 for i in range(cw_len)] for cw in cws]      # bits[row][i]
    out = []
    for i in range(cw_len):
        inter = [bits[(i - j - 1) % sf_app][i] for j in range(sf_app)]
        w = 0
        for b in inter:
            w = (w << 1) | b
        if reduced:
            par = sum(inter) & 1
            w = (w << 2) | (par << 1)
        out.append(w)
    return out


def encode_symbols(payload: bytes, sf: int, bw: float, cr: int = 1, crc: bool = True, explicit: bool = True,
                   ldro: Optional[bool] = None):
    """Payload -> on-air symbol values (0..2**sf-1) for the part after the SFD (header + payload + CRC)."""
    if not 7 <= sf <= 12:
        raise ValueError("PHY coder supports SF7..SF12")
    if cr not in (1, 2, 3, 4):
        raise ValueError("cr must be 1..4 (4/5..4/8)")
    if len(payload) > 255:
        raise ValueError("payload too long")
    if ldro is None:
        ldro = auto_ldro(sf, bw)
    N = 1 << sf
    nibs = []
    if explicit:
        nibs += make_header(len(payload), cr, crc)
    for i, b in enumerate(payload):
        w = b ^ WHITENING[i]
        nibs += [w & 0xF, w >> 4]
    if crc:
        c = payload_crc(payload)
        if c is None:
            c = crc16_ccitt(payload)                 # undefined by the chip for <2 bytes; arbitrary choice
        nibs += [c & 0xF, (c >> 4) & 0xF, (c >> 8) & 0xF, (c >> 12) & 0xF]
    syms = []
    pos = 0
    first = True
    while pos < len(nibs) or first:
        if first:
            sf_app, cr_app, reduced = sf - 2, 4, True
        else:
            sf_app, cr_app, reduced = (sf - 2 if ldro else sf), cr, bool(ldro)
        blk = nibs[pos:pos + sf_app]
        pos += sf_app
        blk = blk + [0] * (sf_app - len(blk))
        cws = [hamming_encode(n, cr_app) for n in blk]
        for w in _interleave_block(cws, 4 + cr_app, sf, reduced):
            syms.append((_inv_gray(w) + 1) % N)
        first = False
    return syms


# ------------------------------------------------------------------------------------------------ decoder
def _deinterleave_block(symbols: Sequence[int], cw_len: int, sf: int, reduced: bool):
    sf_app = sf - 2 if reduced else sf
    N = 1 << sf
    rows = [0] * sf_app
    for i in range(cw_len):
        v = (int(symbols[i]) - 1) % N
        if reduced:
            v >>= 2
        g = v ^ (v >> 1)
        for j in range(sf_app):
            bit = (g >> (sf_app - 1 - j)) & 1
            r = (i - j - 1) % sf_app
            rows[r] |= bit << (cw_len - 1 - i)
    return rows


def _decode_block(symbols, cr_app, sf, reduced, stats):
    cw_len = 4 + cr_app
    nibs = []
    for cw in _deinterleave_block(symbols, cw_len, sf, reduced):
        n, st = hamming_decode(cw, cr_app)
        if st == 1:
            stats["corrected"] += 1
        elif st == 2:
            stats["uncorrectable"] += 1
        nibs.append(n)
    return nibs


def _ascii(b: bytes) -> str:
    return "".join(chr(c) if 32 <= c < 127 else "." for c in b)


def decode_packet(symbols, sf, bw, ldro=None, implicit=None) -> Optional[dict]:
    """Decode raw demodulated symbols (header + payload, after the SFD) into a packet.

    ``implicit``: None for explicit header, else ``{"length": int, "cr": 1..4, "crc": bool}``.
    Returns None when there are fewer than 8 symbols (not even the header block), otherwise a dict (see spec) with
    extra keys: ``uncorrectable``, ``ldro``, ``explicit``, ``n_symbols`` (expected), ``truncated``, ``crc_rx``,
    ``crc_calc``, ``header_checksum_ok``.
    """
    symbols = [int(s) for s in symbols]
    sf = int(sf)
    if len(symbols) < 8 or not 7 <= sf <= 12:
        return None
    if ldro is None:
        ldro = auto_ldro(sf, bw)
    st = {"corrected": 0, "uncorrectable": 0}
    res = {"ok": False, "header_ok": False, "length": 0, "cr": 0, "crc_present": False, "crc_ok": None,
           "payload_hex": "", "payload_ascii": "", "corrected": 0, "uncorrectable": 0, "lorawan": None,
           "ldro": bool(ldro), "explicit": implicit is None, "n_symbols": 0, "truncated": False,
           "crc_rx": None, "crc_calc": None, "header_checksum_ok": None}
    first = _decode_block(symbols[:8], 4, sf, True, st)         # sf-2 nibbles, CR 4/8
    if implicit is None:
        n0, n1, n2, n3, n4 = first[:5]
        length, cr, crc = (n0 << 4) | n1, (n2 >> 1) & 7, bool(n2 & 1)
        chk_ok = header_checksum(n0, n1, n2) == (((n3 & 1) << 4) | n4)
        res["header_checksum_ok"] = chk_ok
        res["length"], res["cr"], res["crc_present"] = length, cr, crc
        res["corrected"], res["uncorrectable"] = st["corrected"], st["uncorrectable"]
        if not chk_ok or cr not in (1, 2, 3, 4) or length == 0:
            return res
        res["header_ok"] = True
        nibs = first[5:]
    else:
        length, cr, crc = int(implicit["length"]), int(implicit["cr"]), bool(implicit.get("crc", True))
        res.update(length=length, cr=cr, crc_present=crc, header_ok=True)
        nibs = first[:]
    need = 2 * length + (4 if crc else 0)
    total = n_frame_symbols(sf, length, cr, crc, implicit is None, ldro, bw)
    res["n_symbols"] = total
    pos = 8
    sf_app = sf - 2 if ldro else sf
    while len(nibs) < need:
        blk = symbols[pos:pos + 4 + cr]
        if len(blk) < 4 + cr:
            res["truncated"] = True
            break
        nibs += _decode_block(blk, cr, sf, bool(ldro), st)
        pos += 4 + cr
    nibs = nibs[:need]
    res["corrected"], res["uncorrectable"] = st["corrected"], st["uncorrectable"]
    nbytes = len(nibs) // 2
    raw = bytes(nibs[2 * i] | (nibs[2 * i + 1] << 4) for i in range(nbytes))
    pl_len = min(length, nbytes)
    payload = bytes(raw[i] ^ WHITENING[i] for i in range(pl_len))
    res["payload_hex"], res["payload_ascii"] = payload.hex(), _ascii(payload)
    if crc and not res["truncated"]:
        rx = raw[length] | (raw[length + 1] << 8)
        calc = payload_crc(payload)
        res["crc_rx"], res["crc_calc"] = rx, calc
        res["crc_ok"] = None if calc is None else (rx == calc)
    res["ok"] = bool(res["header_ok"] and not res["truncated"] and res["crc_ok"] is not False
                     and res["uncorrectable"] == 0)
    if res["crc_ok"] is not False and payload:
        res["lorawan"] = parse_lorawan(payload)
    return res


# ------------------------------------------------------------------------------------------------ LoRaWAN
_MTYPES = ["JoinRequest", "JoinAccept", "UnconfirmedDataUp", "UnconfirmedDataDown", "ConfirmedDataUp",
           "ConfirmedDataDown", "RFU", "Proprietary"]


def parse_lorawan(p: bytes) -> Optional[dict]:
    """Best-effort LoRaWAN 1.0.x MAC header parse (no MIC check, no decryption). None if it does not look like one."""
    if len(p) < 5:
        return None
    mh = p[0]
    mt, major = mh >> 5, mh & 3
    if major != 0 or (mh & 0x1C) or mt >= 6:                        # RFU bits must be zero
        return None
    out = {"mtype": _MTYPES[mt], "mtype_id": mt, "major": major, "uplink": mt in (0, 2, 4)}
    if mt == 0:
        if len(p) != 23:
            return None
        out.update(app_eui=p[1:9][::-1].hex().upper(), dev_eui=p[9:17][::-1].hex().upper(),
                   dev_nonce=int.from_bytes(p[17:19], "little"), mic=p[19:23].hex())
        return out
    if mt == 1:
        if len(p) not in (17, 33):
            return None
        out.update(frm_payload_len=len(p) - 5, mic=p[-4:].hex())
        return out
    if len(p) < 12:
        return None
    fctrl = p[5]
    fopts = fctrl & 0xF
    if 8 + fopts > len(p) - 4:
        return None
    out.update(devaddr=p[1:5][::-1].hex().upper(), fctrl=fctrl, adr=bool(fctrl & 0x80), ack=bool(fctrl & 0x20),
               fopts_len=fopts, fcnt=int.from_bytes(p[6:8], "little"), mic=p[-4:].hex())
    rest = len(p) - 4 - 8 - fopts
    if rest > 0:
        out["fport"] = p[8 + fopts]
        out["frm_payload_len"] = rest - 1
    else:
        out["fport"] = None
        out["frm_payload_len"] = 0
    return out
