"""LoRaWAN 1.0.x / 1.1 frame decoder, MIC verification, payload decryption and regional plans.

Pure module (no aiohttp / numpy): ``crypto`` is the only dependency, so ``websdr/apps/ism/rtl433`` can import it later.

Public API
----------
``parse(phy_payload: bytes, *, keys=None, tracker=None, freq_hz=None, sf=None, bw=None) -> dict``
    full layered decode of one PHYPayload. ``keys`` is a :class:`KeyStore` (optional), ``tracker`` a
    :class:`FCntTracker` (optional).
``parse_frame(p)``         structure only (no keys): MHDR, DevAddr, FCtrl, FCnt16, FOpts, FPort, FRMPayload, MIC.
``verify_mic_10(nwk_skey, phy, devaddr, fcnt32, uplink)``  /  ``decrypt_frm_payload(key, payload, devaddr, fcnt32, uplink)``
``join_request_mic`` / ``decrypt_join_accept`` / ``derive_session_keys`` (1.0.x), ``derive_session_keys_11``.
``devaddr_info(devaddr)``  NetID / NwkID / type prefix.  ``suggest_plan(freq_hz, sf, bw)``  regional plan hints.
``parse_mac_commands(data, uplink)``  FOpts / FPort 0 MAC command parser.

Sources: LoRaWAN L2 1.0.4 / 1.1 specifications and the LoRa Alliance regional parameters RP002-1.0.x (written from the
public specs; no code copied). Test vectors: tests/test_lora_lorawan.py. Never verified on a real over-the-air capture.
"""
from __future__ import annotations

from typing import Optional

from .crypto import aes_cmac, aes_ecb, aes_encrypt

MTYPES = ["JoinRequest", "JoinAccept", "UnconfirmedDataUp", "UnconfirmedDataDown", "ConfirmedDataUp",
          "ConfirmedDataDown", "RejoinRequest", "Proprietary"]


def _h(b: bytes) -> str:
    return bytes(b).hex().upper()


def _le(b: bytes) -> int:
    return int.from_bytes(b, "little")


# ================================================================================================ DevAddr / NetID
_ADDR_TYPES = [  # (prefix bits, prefix width, NwkID bits, NwkAddr bits)
    (0b0, 1, 6, 25), (0b10, 2, 6, 24), (0b110, 3, 9, 20), (0b1110, 4, 11, 17),
    (0b11110, 5, 12, 15), (0b111110, 6, 13, 13), (0b1111110, 7, 15, 10), (0b11111110, 8, 17, 7)]


def devaddr_info(devaddr: int) -> dict:
    """DevAddr -> address type, NwkID, NwkAddr and the matching NetID (LoRaWAN 1.0.4 / 1.1 DevAddr space).

    The NetID is reconstructed as ``NetType << 21 | NwkID`` (NetType == address type): e.g. 0x26011BDA -> NetID 000013 (TTN).
    """
    d = int(devaddr) & 0xFFFFFFFF
    for t, (pre, w, nb, ab) in enumerate(_ADDR_TYPES):
        if d >> (32 - w) == pre:
            nwk_id = (d >> ab) & ((1 << nb) - 1)
            return {"devaddr": f"{d:08X}", "type": t, "prefix": format(pre, f"0{w}b"), "nwk_id": nwk_id,
                    "nwk_addr": d & ((1 << ab) - 1), "net_id": f"{(t << 21) | nwk_id:06X}"}
    return {"devaddr": f"{d:08X}", "type": None}


KNOWN_NETIDS = {"000000": "Experimental / private", "000001": "Experimental / private", "000013": "The Things Network",
                "000002": "Actility", "000003": "Proximus", "000004": "Swisscom", "000005": "Fastnet",
                "000006": "Orange", "00000A": "Helium (legacy)", "C00053": "Helium"}


# ================================================================================================ MAC commands
# (cid, name, uplink-length of the request/answer payload, downlink-length); None = command not valid in that direction
_MAC = {
    0x01: ("ResetInd/ResetConf", 1, 1), 0x02: ("LinkCheckReq/LinkCheckAns", 0, 2),
    0x03: ("LinkADRAns/LinkADRReq", 1, 4), 0x04: ("DutyCycleAns/DutyCycleReq", 0, 1),
    0x05: ("RXParamSetupAns/RXParamSetupReq", 1, 4), 0x06: ("DevStatusAns/DevStatusReq", 2, 0),
    0x07: ("NewChannelAns/NewChannelReq", 1, 5), 0x08: ("RXTimingSetupAns/RXTimingSetupReq", 0, 1),
    0x09: ("TxParamSetupAns/TxParamSetupReq", 0, 1), 0x0A: ("DlChannelAns/DlChannelReq", 1, 4),
    0x0B: ("RekeyInd/RekeyConf", 1, 1), 0x0C: ("ADRParamSetupAns/ADRParamSetupReq", 0, 1),
    0x0D: ("DeviceTimeReq/DeviceTimeAns", 0, 5), 0x0E: ("-/ForceRejoinReq", None, 2),
    0x0F: ("RejoinParamSetupAns/RejoinParamSetupReq", 1, 1), 0x10: ("PingSlotInfoReq/-", 1, None),
    0x11: ("PingSlotChannelAns/PingSlotChannelReq", 1, 4), 0x12: ("-/BeaconTimingAns", None, 3),
    0x13: ("BeaconFreqAns/BeaconFreqReq", 1, 3),
}


def _freq(b: bytes) -> int:
    return _le(b) * 100


def _mac_fields(cid: int, up: bool, d: bytes) -> dict:
    f: dict = {}
    if cid == 0x02 and not up:
        f = {"margin_db": d[0], "gateway_count": d[1]}
    elif cid == 0x03 and not up:
        f = {"data_rate": d[0] >> 4, "tx_power": d[0] & 0xF, "ch_mask": f"{_le(d[1:3]):016b}",
             "redundancy": {"ch_mask_cntl": (d[3] >> 4) & 7, "nb_trans": d[3] & 0xF}}
    elif cid == 0x03 and up:
        f = {"power_ack": bool(d[0] & 4), "data_rate_ack": bool(d[0] & 2), "channel_mask_ack": bool(d[0] & 1)}
    elif cid == 0x04 and not up:
        f = {"max_duty_cycle": d[0] & 0xF, "duty_cycle": "1/%d" % (1 << (d[0] & 0xF))}
    elif cid == 0x05 and not up:
        f = {"rx1_dr_offset": (d[0] >> 4) & 7, "rx2_data_rate": d[0] & 0xF, "rx2_freq_hz": _freq(d[1:4])}
    elif cid == 0x05 and up:
        f = {"rx1_dr_offset_ack": bool(d[0] & 4), "rx2_dr_ack": bool(d[0] & 2), "channel_ack": bool(d[0] & 1)}
    elif cid == 0x06 and up:
        bat = d[0]
        f = {"battery": bat, "battery_text": {0: "external power", 255: "unknown"}.get(bat, f"{bat}/254"),
             "snr_db": ((d[1] & 0x3F) - 64 if d[1] & 0x20 else d[1] & 0x3F)}
    elif cid == 0x07 and not up:
        f = {"ch_index": d[0], "freq_hz": _freq(d[1:4]), "min_dr": d[4] & 0xF, "max_dr": d[4] >> 4}
    elif cid in (0x07, 0x0A) and up:
        f = {"data_rate_range_ok": bool(d[0] & 2), "channel_freq_ok": bool(d[0] & 1)}
    elif cid == 0x08 and not up:
        f = {"rx1_delay_s": (d[0] & 0xF) or 1}
    elif cid == 0x09 and not up:
        f = {"downlink_dwell": bool(d[0] & 0x20), "uplink_dwell": bool(d[0] & 0x10), "max_eirp_idx": d[0] & 0xF}
    elif cid == 0x0A and not up:
        f = {"ch_index": d[0], "freq_hz": _freq(d[1:4])}
    elif cid == 0x0D and not up:
        f = {"gps_epoch_s": _le(d[:4]), "fraction_ms": d[4] * 1000 // 256}
    elif cid in (0x01, 0x0B):
        f = {"minor_version": d[0] & 0xF}
    elif cid == 0x0C and not up:
        f = {"limit_exp": d[0] >> 4, "delay_exp": d[0] & 0xF}
    elif cid == 0x11 and not up:
        f = {"freq_hz": _freq(d[:3]), "dr_range": d[3]}
    elif cid in (0x12, 0x13) and not up:
        f = {"delay": _le(d[:2]), "channel": d[2]} if cid == 0x12 else {"freq_hz": _freq(d)}
    return f


def parse_mac_commands(data: bytes, uplink: bool) -> list:
    """Parse a MAC command stream (FOpts or FPort 0 payload). Stops (``truncated``/``unknown``) at the first problem."""
    out, i = [], 0
    while i < len(data):
        cid = data[i]
        ent = _MAC.get(cid)
        if ent is None:
            out.append({"cid": cid, "name": "Proprietary/unknown" if cid >= 0x80 else "RFU", "raw": data[i + 1:].hex(),
                        "unknown": True})
            break
        names = ent[0].split("/")
        name = names[0] if uplink else names[1]
        ln = ent[1] if uplink else ent[2]
        if ln is None:
            out.append({"cid": cid, "name": f"{name} (not valid {'up' if uplink else 'down'}link)",
                        "raw": data[i + 1:].hex(), "unknown": True})
            break
        d = data[i + 1:i + 1 + ln]
        c = {"cid": cid, "name": name, "raw": d.hex(), "direction": "up" if uplink else "down"}
        if len(d) < ln:
            c["truncated"] = True
            out.append(c)
            break
        c["fields"] = _mac_fields(cid, uplink, d)
        out.append(c)
        i += 1 + ln
    return out


# ================================================================================================ frame structure
def parse_frame(p: bytes) -> Optional[dict]:
    """Structure of a PHYPayload. None if it cannot be a LoRaWAN frame (RFU bits, wrong length)."""
    p = bytes(p)
    if len(p) < 5:
        return None
    mh = p[0]
    mt, major = mh >> 5, mh & 3
    if major != 0 or (mh & 0x1C):
        return None
    out = {"mhdr": mh, "mtype": MTYPES[mt], "mtype_id": mt, "major": major, "len": len(p),
           "uplink": mt in (0, 2, 4, 6)}
    if mt == 0:
        if len(p) != 23:
            return None
        out.update(join_eui=_h(p[1:9][::-1]), app_eui=_h(p[1:9][::-1]), dev_eui=_h(p[9:17][::-1]),
                   dev_nonce=_le(p[17:19]), mic=p[-4:].hex())
        return out
    if mt == 1:
        if len(p) not in (17, 33):
            return None
        out.update(encrypted_hex=p[1:-4].hex(), mic_enc=p[-4:].hex(), cflist_present=len(p) == 33)
        return out
    if mt in (6, 7):
        return None if mt == 6 else {**out, "payload_hex": p[1:].hex()}
    if len(p) < 12:
        return None
    up = mt in (2, 4)
    fc = p[5]
    fopts_len = fc & 0xF
    if 8 + fopts_len > len(p) - 4:
        return None
    fctrl = {"adr": bool(fc & 0x80), "ack": bool(fc & 0x20), "fopts_len": fopts_len}
    if up:
        fctrl["adr_ack_req"] = bool(fc & 0x40)
        fctrl["class_b"] = bool(fc & 0x10)
    else:
        fctrl["fpending"] = bool(fc & 0x10)
    rest = p[8 + fopts_len:-4]
    out.update(devaddr=_h(p[1:5][::-1]), devaddr_int=_le(p[1:5]), fctrl_byte=fc, fctrl=fctrl,
               fcnt16=_le(p[6:8]), fopts_hex=p[8:8 + fopts_len].hex(), mic=p[-4:].hex(),
               fport=rest[0] if rest else None, frm_payload_hex=rest[1:].hex() if rest else "",
               confirmed=mt in (4, 5), has_fport=bool(rest))
    return out


# ================================================================================================ MIC / encryption (1.0.x)
def _b_block(first: int, devaddr: int, fcnt32: int, uplink: bool, last: int) -> bytes:
    return (bytes([first, 0, 0, 0, 0, 0 if uplink else 1]) + devaddr.to_bytes(4, "little") +
            fcnt32.to_bytes(4, "little") + bytes([0, last & 0xFF]))


def data_mic_10(nwk_skey: bytes, phy: bytes, devaddr: int, fcnt32: int, uplink: bool) -> bytes:
    """MIC of a data frame (1.0.x): cmac(NwkSKey, B0 | MHDR..FRMPayload)[:4]. ``phy`` includes the 4 MIC bytes."""
    msg = bytes(phy[:-4])
    return aes_cmac(nwk_skey, _b_block(0x49, devaddr, fcnt32, uplink, len(msg)) + msg)[:4]


def verify_mic_10(nwk_skey: bytes, phy: bytes, devaddr: int, fcnt32: int, uplink: bool) -> bool:
    return data_mic_10(nwk_skey, phy, devaddr, fcnt32, uplink) == bytes(phy[-4:])


def data_mic_11(f_nwk_s_int: bytes, s_nwk_s_int: bytes, phy: bytes, devaddr: int, fcnt32: int, uplink: bool,
                conf_fcnt: int = 0, tx_dr: int = 0, tx_ch: int = 0) -> bytes:
    """1.1 MIC: uplink = cmacS[0:2] | cmacF[0:2] (B1 carries ConfFCnt/TxDr/TxCh); downlink = cmac(SNwkSIntKey, B0)[:4]."""
    msg = bytes(phy[:-4])
    ln = len(msg)
    if uplink:
        b0 = (bytes([0x49, 0, 0, 0, 0, 0]) + devaddr.to_bytes(4, "little") + fcnt32.to_bytes(4, "little") + bytes([0, ln & 0xFF]))
        b1 = (bytes([0x49]) + conf_fcnt.to_bytes(2, "little") + bytes([tx_dr & 0xFF, tx_ch & 0xFF, 0]) +
              devaddr.to_bytes(4, "little") + fcnt32.to_bytes(4, "little") + bytes([0, ln & 0xFF]))
        return aes_cmac(s_nwk_s_int, b1 + msg)[:2] + aes_cmac(f_nwk_s_int, b0 + msg)[:2]
    b0 = (bytes([0x49]) + conf_fcnt.to_bytes(2, "little") + bytes([0, 0, 1]) + devaddr.to_bytes(4, "little") +
          fcnt32.to_bytes(4, "little") + bytes([0, ln & 0xFF]))
    return aes_cmac(s_nwk_s_int, b0 + msg)[:4]


def decrypt_frm_payload(key: bytes, payload: bytes, devaddr: int, fcnt32: int, uplink: bool) -> bytes:
    """FRMPayload encryption/decryption (symmetric): keystream blocks S_i = aes_encrypt(key, A_i), i = 1.."""
    out = bytearray()
    for i in range((len(payload) + 15) // 16):
        a = _b_block(0x01, devaddr, fcnt32, uplink, i + 1)
        ks = aes_encrypt(key, a)
        out += bytes(x ^ y for x, y in zip(payload[16 * i:16 * i + 16], ks))
    return bytes(out)


# ---- join
def join_request_mic(app_key: bytes, phy: bytes) -> bytes:
    return aes_cmac(app_key, bytes(phy[:-4]))[:4]


def decrypt_join_accept(app_key: bytes, phy: bytes) -> dict:
    """Join-accept PHYPayload -> fields. (The network 'decrypts' with AES-decrypt, so the device encrypts.)

    Returns ``{"mic_ok": bool, "app_nonce", "net_id", "devaddr", "dl_settings", "rx_delay", "cflist", ...}``.
    1.0.x MIC only: for 1.1 (OptNeg in DLSettings) the MIC needs join-request context and is reported as None.
    """
    phy = bytes(phy)
    plain = bytes([phy[0]]) + aes_ecb(app_key, phy[1:], decrypt=False)
    body, mic = plain[1:-4], plain[-4:]
    dls = body[10]
    opt_neg = bool(dls & 0x80)
    mic_calc = aes_cmac(app_key, plain[:-4])[:4]
    d = {"mic": mic.hex(), "mic_ok": None if opt_neg else mic_calc == mic, "opt_neg": opt_neg,
         "app_nonce": _le(body[0:3]), "app_nonce_bytes": body[0:3], "net_id": _h(body[3:6][::-1]),
         "devaddr": _h(body[6:10][::-1]), "devaddr_int": _le(body[6:10]), "dl_settings": dls,
         "rx1_dr_offset": (dls >> 4) & 7, "rx2_dr": dls & 0xF, "rx_delay_s": (body[11] & 0xF) or 1,
         "cflist": body[12:].hex(), "plain_hex": plain.hex()}
    d["net_id_bytes"] = body[3:6]
    return d


def derive_session_keys(app_key: bytes, app_nonce: bytes, net_id: bytes, dev_nonce: int) -> dict:
    """1.0.x: NwkSKey/AppSKey = aes128_encrypt(AppKey, 0x01|0x02 | AppNonce | NetID | DevNonce | pad). Nonces little endian."""
    tail = bytes(app_nonce) + bytes(net_id) + int(dev_nonce).to_bytes(2, "little") + bytes(7)
    return {"nwk_skey": aes_encrypt(app_key, b"\x01" + tail), "app_skey": aes_encrypt(app_key, b"\x02" + tail)}


def derive_session_keys_11(nwk_key: bytes, app_key: bytes, join_nonce: bytes, join_eui: bytes, dev_nonce: int) -> dict:
    """1.1 (written from the spec, untested against a real network): FNwkSIntKey, SNwkSIntKey, NwkSEncKey, AppSKey.
    Byte strings little endian (``join_eui`` as on the air)."""
    tail = bytes(join_nonce) + bytes(join_eui) + int(dev_nonce).to_bytes(2, "little") + bytes(4)
    return {"f_nwk_s_int_key": aes_encrypt(nwk_key, b"\x01" + tail), "app_skey": aes_encrypt(app_key, b"\x02" + tail),
            "s_nwk_s_int_key": aes_encrypt(nwk_key, b"\x03" + tail), "nwk_s_enc_key": aes_encrypt(nwk_key, b"\x04" + tail)}


# ================================================================================================ key store / FCnt tracker
def _key(v) -> Optional[bytes]:
    if v is None or v == "":
        return None
    b = bytes.fromhex(v) if isinstance(v, str) else bytes(v)
    if len(b) != 16:
        raise ValueError("keys are 16 bytes (32 hex digits)")
    return b


class KeyStore:
    """In-memory LoRaWAN keys (never written to disk by this module).

    ``sessions``: DevAddr(int) -> {nwk_skey, app_skey[, f_nwk_s_int_key, s_nwk_s_int_key, nwk_s_enc_key]};
    ``app_keys``: list of (label, AppKey) tried for join requests/accepts; join-accepts that decrypt add a session here.
    """

    def __init__(self) -> None:
        self.sessions: dict = {}
        self.app_keys: list = []
        self.joins: dict = {}            # (dev_eui, nonce) -> join request info (for deriving keys from the accept)
        self.last_join: Optional[dict] = None

    def set_session(self, devaddr, nwk_skey=None, app_skey=None, **more) -> None:
        d = int(devaddr, 16) if isinstance(devaddr, str) else int(devaddr)
        s = {"nwk_skey": _key(nwk_skey), "app_skey": _key(app_skey)}
        s.update({k: _key(v) for k, v in more.items()})
        self.sessions[d] = s

    def add_app_key(self, app_key, label: str = "") -> None:
        k = _key(app_key)
        if k is not None and all(k != a for _, a in self.app_keys):
            self.app_keys.append((label, k))

    def clear(self) -> None:
        self.sessions.clear()
        self.app_keys.clear()
        self.joins.clear()
        self.last_join = None

    def summary(self) -> dict:
        """Safe description (no key material)."""
        return {"sessions": [f"{d:08X}" for d in self.sessions], "app_keys": len(self.app_keys)}


class FCntTracker:
    """Per (DevAddr, direction) 32-bit frame counter inference and anomaly flags."""

    def __init__(self) -> None:
        self.last: dict = {}

    def candidates(self, devaddr: int, uplink: bool, fcnt16: int) -> list:
        last = self.last.get((devaddr, uplink))
        if last is None:
            return [fcnt16]
        hi = last & ~0xFFFF
        cands = [hi | fcnt16]
        if cands[0] < last:
            cands.append(cands[0] + 0x10000)                          # rollover
        cands.append(fcnt16)                                          # device reset
        return list(dict.fromkeys(cands))

    def update(self, devaddr: int, uplink: bool, fcnt32: int) -> dict:
        key = (devaddr, uplink)
        last = self.last.get(key)
        res = {"fcnt32": fcnt32, "previous": last, "duplicate": False, "gap": 0, "reset": False, "rollover": False}
        if last is not None:
            if fcnt32 == last:
                res["duplicate"] = True
            elif fcnt32 > last:
                res["gap"] = fcnt32 - last - 1
                res["rollover"] = (fcnt32 >> 16) > (last >> 16)
            else:
                res["reset"] = True
        if last is None or fcnt32 != last:
            self.last[key] = fcnt32 if (last is None or fcnt32 > last or res["reset"]) else last
        return res

    def pick(self, devaddr: int, uplink: bool, fcnt16: int, verify=None) -> tuple:
        """-> (fcnt32, how) where ``how`` is 'mic' when a candidate verified the MIC, else 'inferred'."""
        cands = self.candidates(devaddr, uplink, fcnt16)
        if verify is not None:
            for c in cands:
                if verify(c):
                    return c, "mic"
        last = self.last.get((devaddr, uplink))
        if last is None:
            return cands[0], "inferred"
        # no MIC help: prefer the nearest forward counter, else treat as reset
        fwd = [c for c in cands if c >= last]
        return (min(fwd) if fwd else cands[-1]), "inferred"


# ================================================================================================ regional plans
def _eu(freqs, rx2, rx2dr=0, name="EU868"):
    return {"dr": {0: (12, 125), 1: (11, 125), 2: (10, 125), 3: (9, 125), 4: (8, 125), 5: (7, 125), 6: (7, 250)},
            "default_up": freqs, "rx2": (rx2, rx2dr)}


PLANS = {
    "EU868": {"name": "EU863-870", "range": (863e6, 870e6), "dr": {0: (12, 125), 1: (11, 125), 2: (10, 125), 3: (9, 125),
              4: (8, 125), 5: (7, 125), 6: (7, 250)}, "default_up": [868.1e6, 868.3e6, 868.5e6],
              "channels": [867.1e6, 867.3e6, 867.5e6, 867.7e6, 867.9e6], "rx2": (869.525e6, 0),
              "note": "FSK DR7 (50 kbps) is not LoRa. 1 % duty cycle on 868.0-868.6."},
    "US915": {"name": "US902-928", "range": (902e6, 928e6), "dr": {0: (10, 125), 1: (9, 125), 2: (8, 125), 3: (7, 125),
              4: (8, 500), 8: (12, 500), 9: (11, 500), 10: (10, 500), 11: (9, 500), 12: (8, 500), 13: (7, 500)},
              "up125": (902.3e6, 0.2e6, 64), "up500": (903.0e6, 1.6e6, 8), "down500": (923.3e6, 0.6e6, 8),
              "note": "Sub-band n = channels 8(n-1)..8n-1 (+ 500 kHz channel 64+n-1). TTN uses sub-band 2 (903.9-905.3)."},
    "AU915": {"name": "AU915-928", "range": (915e6, 928e6), "dr": {0: (12, 125), 1: (11, 125), 2: (10, 125), 3: (9, 125),
              4: (8, 125), 5: (7, 125), 6: (8, 500), 8: (12, 500), 9: (11, 500), 10: (10, 500), 11: (9, 500),
              12: (8, 500), 13: (7, 500)}, "up125": (915.2e6, 0.2e6, 64), "up500": (915.9e6, 1.6e6, 8),
              "down500": (923.3e6, 0.6e6, 8), "note": "TTN uses sub-band 2 (916.8-918.2)."},
    "AS923": {"name": "AS923", "range": (915e6, 928e6), "dr": {0: (12, 125), 1: (11, 125), 2: (10, 125), 3: (9, 125),
              4: (8, 125), 5: (7, 125), 6: (7, 250)}, "default_up": [923.2e6, 923.4e6], "rx2": (923.2e6, 2),
              "note": "AS923-1; -2/-3/-4 shift the band (AS923-2 921.4/921.6, AS923-3 916.6/916.8)."},
    "KR920": {"name": "KR920-923", "range": (920.9e6, 923.3e6), "dr": {0: (12, 125), 1: (11, 125), 2: (10, 125),
              3: (9, 125), 4: (8, 125), 5: (7, 125)}, "default_up": [922.1e6, 922.3e6, 922.5e6], "rx2": (921.9e6, 0),
              "note": "Listen-before-talk required."},
    "IN865": {"name": "IN865-867", "range": (865e6, 867e6), "dr": {0: (12, 125), 1: (11, 125), 2: (10, 125),
              3: (9, 125), 4: (8, 125), 5: (7, 125)}, "default_up": [865.0625e6, 865.4025e6, 865.985e6],
              "rx2": (866.55e6, 2), "note": ""},
    "EU433": {"name": "EU433", "range": (433.05e6, 434.79e6), "dr": {0: (12, 125), 1: (11, 125), 2: (10, 125),
              3: (9, 125), 4: (8, 125), 5: (7, 125), 6: (7, 250)}, "default_up": [433.175e6, 433.375e6, 433.575e6],
              "rx2": (434.665e6, 0), "note": ""},
}


def datarate_for(plan: str, sf: int, bw_khz: float) -> Optional[int]:
    for dr, (s, b) in PLANS[plan]["dr"].items():
        if s == sf and abs(b - bw_khz) < 1:
            return dr
    return None


def channel_for(plan: str, freq_hz: float) -> Optional[dict]:
    """Channel description for ``freq_hz`` in ``plan`` ({"index", "kind", ...}) or None."""
    p = PLANS[plan]
    tol = 5e3
    for f in p.get("default_up", []):
        if abs(freq_hz - f) < tol:
            return {"kind": "default uplink", "index": p["default_up"].index(f)}
    for i, f in enumerate(p.get("channels", [])):
        if abs(freq_hz - f) < tol:
            return {"kind": "additional uplink", "index": len(p["default_up"]) + i}
    if "rx2" in p and abs(freq_hz - p["rx2"][0]) < tol:
        return {"kind": "RX2 downlink", "index": None, "rx2_dr": p["rx2"][1]}
    if "up125" in p:
        f0, st, n = p["up125"]
        i = round((freq_hz - f0) / st)
        if 0 <= i < n and abs(freq_hz - (f0 + i * st)) < tol:
            return {"kind": "uplink 125 kHz", "index": i, "sub_band": i // 8 + 1}
        f0, st, n = p["up500"]
        i = round((freq_hz - f0) / st)
        if 0 <= i < n and abs(freq_hz - (f0 + i * st)) < tol:
            return {"kind": "uplink 500 kHz", "index": 64 + i, "sub_band": i + 1}
        f0, st, n = p["down500"]
        i = round((freq_hz - f0) / st)
        if 0 <= i < n and abs(freq_hz - (f0 + i * st)) < tol:
            return {"kind": "downlink 500 kHz", "index": i}
    return None


def suggest_plan(freq_hz: float, sf: Optional[int] = None, bw_hz: Optional[float] = None) -> list:
    """Plans whose band contains ``freq_hz`` -> [{plan, name, channel, data_rate, note}], best matches first."""
    out = []
    for key, p in PLANS.items():
        lo, hi = p["range"]
        if not lo <= freq_hz <= hi:
            continue
        ch = channel_for(key, freq_hz)
        dr = datarate_for(key, sf, bw_hz / 1000.0) if sf and bw_hz else None
        out.append({"plan": key, "name": p["name"], "channel": ch, "data_rate": dr, "note": p["note"],
                    "score": (ch is not None) * 2 + (dr is not None)})
    out.sort(key=lambda r: -r["score"])
    return out


# ================================================================================================ full decode
def parse(phy: bytes, *, keys: Optional[KeyStore] = None, tracker: Optional[FCntTracker] = None,
          freq_hz: Optional[float] = None, sf: Optional[int] = None, bw: Optional[float] = None,
          update_tracker: bool = True) -> Optional[dict]:
    """Layered decode of one PHYPayload (see module doc). Returns None if the bytes are not a LoRaWAN frame."""
    f = parse_frame(phy)
    if f is None:
        return None
    phy = bytes(phy)
    f["mic_status"] = "unknown"          # ok | bad | unknown (no key)
    if freq_hz:
        f["plans"] = suggest_plan(freq_hz, sf, bw)
    mt = f["mtype_id"]
    if mt == 0:
        ks = keys.app_keys if keys else []
        for label, k in ks:
            if join_request_mic(k, phy) == phy[-4:]:
                f.update(mic_status="ok", mic_key_label=label)
                keys.joins[(f["dev_eui"], f["dev_nonce"])] = {"app_key": k, "join_eui": phy[1:9], "dev_nonce": f["dev_nonce"]}
                keys.last_join = keys.joins[(f["dev_eui"], f["dev_nonce"])]
                break
        else:
            if ks:
                f["mic_status"] = "bad"
        return f
    if mt == 1:
        ks = keys.app_keys if keys else []
        for label, k in ks:
            j = decrypt_join_accept(k, phy)
            if j["mic_ok"]:
                f.update(mic_status="ok", mic_key_label=label)
                f["join_accept"] = {x: j[x] for x in ("net_id", "devaddr", "dl_settings", "rx1_dr_offset", "rx2_dr",
                                                       "rx_delay_s", "cflist", "app_nonce")}
                f["devaddr"] = j["devaddr"]
                f["devaddr_info"] = devaddr_info(j["devaddr_int"])
                lj = keys.last_join if keys else None
                if lj is not None and lj["app_key"] == k:
                    sk = derive_session_keys(k, j["app_nonce_bytes"], j["net_id_bytes"], lj["dev_nonce"])
                    keys.set_session(j["devaddr_int"], sk["nwk_skey"], sk["app_skey"])
                    f["session_keys_derived"] = True
                else:
                    f["session_keys_derived"] = False
                    f["note"] = "No matching join request seen: DevNonce unknown, session keys not derived."
                return f
        if ks:
            f["mic_status"] = "bad"
        return f
    if "devaddr" not in f:
        return f
    d = f["devaddr_int"]
    up = f["uplink"]
    f["devaddr_info"] = devaddr_info(d)
    f["net_name"] = KNOWN_NETIDS.get(f["devaddr_info"].get("net_id"))
    sess = keys.sessions.get(d) if keys else None
    nwk = sess.get("nwk_skey") if sess else None
    fc16 = f["fcnt16"]
    verify = (lambda c: verify_mic_10(nwk, phy, d, c, up)) if nwk else None
    if tracker is not None:
        fcnt, how = tracker.pick(d, up, fc16, verify)
    else:
        fcnt, how = fc16, "16-bit"
        if verify:
            for c in (fc16, fc16 | 0x10000):
                if verify(c):
                    fcnt, how = c, "mic"
                    break
    f["fcnt32"], f["fcnt_source"] = fcnt, how
    if nwk:
        ok = verify_mic_10(nwk, phy, d, fcnt, up)
        f["mic_status"] = "ok" if ok else "bad"
        f["mic_expected"] = data_mic_10(nwk, phy, d, fcnt, up).hex()
        if not ok and sess.get("f_nwk_s_int_key") and sess.get("s_nwk_s_int_key"):
            tx_dr = datarate_for(f["plans"][0]["plan"], sf, bw / 1000.0) if f.get("plans") and sf and bw else 0
            m = data_mic_11(sess["f_nwk_s_int_key"], sess["s_nwk_s_int_key"], phy, d, fcnt, up, 0, tx_dr or 0, 0)
            if m == phy[-4:]:
                f["mic_status"], f["lorawan_version"] = "ok", "1.1"
    elif sess and sess.get("f_nwk_s_int_key") and sess.get("s_nwk_s_int_key"):
        m = data_mic_11(sess["f_nwk_s_int_key"], sess["s_nwk_s_int_key"], phy, d, fcnt, up)
        f["mic_status"] = "ok" if m == phy[-4:] else "bad"
        f["lorawan_version"] = "1.1"
    if tracker is not None and update_tracker:
        f["fcnt_track"] = tracker.update(d, up, fcnt)
    # MAC commands
    fo = bytes.fromhex(f["fopts_hex"])
    if fo:
        f["fopts_commands"] = parse_mac_commands(fo, up)
    frm = bytes.fromhex(f["frm_payload_hex"])
    if frm and f["mic_status"] != "bad" and sess:
        port = f["fport"]
        key = (sess.get("nwk_s_enc_key") or sess.get("nwk_skey")) if port == 0 else sess.get("app_skey")
        if key:
            pt = decrypt_frm_payload(key, frm, d, fcnt, up)
            f["frm_payload_plain_hex"] = pt.hex()
            f["frm_payload_ascii"] = "".join(chr(c) if 32 <= c < 127 else "." for c in pt)
            if port == 0:
                f["mac_commands"] = parse_mac_commands(pt, up)
    elif frm and f["fport"] == 0 and not sess:
        pass
    return f
