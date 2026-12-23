"""Meshtastic over-the-air packet decoder: presets, regions/slots, radio header, AES-CTR channel decryption, protobuf.

Pure module (no aiohttp / numpy). Written from the public Meshtastic documentation and protobuf definitions:
  * https://meshtastic.org/docs/overview/radio-settings/            presets, regions, default slot
  * https://meshtastic.org/docs/overview/encryption/                 AES-CTR, default key, channel hash
  * https://github.com/meshtastic/protobufs  meshtastic/mesh.proto (Data, Position, User, Routing, RouteDiscovery,
    NeighborInfo), mqtt.proto (MapReport), telemetry.proto (Telemetry, DeviceMetrics, EnvironmentMetrics),
    portnums.proto (PortNum). Field numbers below were read from those files (master, 2026).
  * Over-the-air layout (16-byte header, nonce, flags) and the slot hash (djb2) are from the firmware behaviour as
    documented; they are reimplemented, not copied (the firmware is GPL-3.0, this project too).
Not verified against a real over-the-air capture; see docs/lora-debug.md.
"""
from __future__ import annotations

import struct
from typing import Optional

from .crypto import aes_ctr

SYNC_WORD = 0x2B
PREAMBLE = 16

# name -> (SF, BW Hz, CR denominator-4 i.e. 5..8). Source: meshtastic.org radio-settings + firmware modem presets.
PRESETS = {
    "ShortTurbo": (7, 500000, 5), "ShortFast": (7, 250000, 5), "ShortSlow": (8, 250000, 5),
    "MediumFast": (9, 250000, 5), "MediumSlow": (10, 250000, 5), "LongFast": (11, 250000, 5),
    "LongModerate": (11, 125000, 8), "LongSlow": (12, 125000, 8), "LongTurbo": (11, 500000, 8),
    "VeryLongSlow": (12, 62500, 8),
}
PRESET_NOTES = {"VeryLongSlow": "62.5 kHz: deprecated; the RTL-SDR channel filter of this app supports 125/250/500 kHz only",
                "LongTurbo": "500 kHz; not legal in all regions", "ShortTurbo": "500 kHz; not legal in all regions"}

# region -> (freq_start MHz, freq_end MHz, spacing MHz). Default slot width = bandwidth (+ spacing).
REGIONS = {
    "US": (902.0, 928.0, 0.0), "EU_433": (433.0, 434.0, 0.0), "EU_868": (869.4, 869.65, 0.0), "CN": (470.0, 510.0, 0.0),
    "JP": (920.5, 923.5, 0.0), "ANZ": (915.0, 928.0, 0.0), "RU": (868.7, 869.2, 0.0), "KR": (920.0, 923.0, 0.0),
    "TW": (920.0, 925.0, 0.0), "IN": (865.0, 867.0, 0.0), "NZ_865": (864.0, 868.0, 0.0), "TH": (920.0, 925.0, 0.0),
    "UA_433": (433.0, 434.7, 0.0), "UA_868": (868.0, 868.6, 0.0), "MY_433": (433.0, 435.0, 0.0),
    "MY_919": (919.0, 924.0, 0.0), "SG_923": (917.0, 925.0, 0.0), "LORA_24": (2400.0, 2483.5, 0.0),
}

DEFAULT_PSK = bytes([0xD4, 0xF1, 0xBB, 0x3A, 0x20, 0x29, 0x07, 0x59, 0xF0, 0xBC, 0xFF, 0xAB, 0xCF, 0x4E, 0x69, 0x01])


def djb2(s: str) -> int:
    h = 5381
    for c in s.encode():
        h = ((h << 5) + h + c) & 0xFFFFFFFF
    return h


def num_channels(region: str, bw_hz: float) -> int:
    lo, hi, sp = REGIONS[region]
    return max(int((hi - lo) / (sp + bw_hz / 1e6) + 1e-9), 1)


def slot_frequency(region: str, preset: str, channel_name: Optional[str] = None, slot: Optional[int] = None) -> dict:
    """Default centre frequency for ``preset`` in ``region``. ``slot`` is 1-based (as in the app); None -> hash of the
    channel name (empty/None -> the preset's display name, e.g. "LongFast") modulo the number of slots."""
    sf, bw, cr = PRESETS[preset]
    lo, hi, sp = REGIONS[region]
    n = num_channels(region, bw)
    name = channel_name or preset
    idx = (djb2(name) % n) if not slot else (int(slot) - 1) % n
    f = (lo + (bw / 2e6) + idx * (bw / 1e6 + sp)) * 1e6
    return {"freq_hz": round(f), "slot": idx + 1, "num_slots": n, "sf": sf, "bw": bw, "cr": cr, "preset": preset,
            "region": region}


def all_slots(region: str, preset: str) -> list:
    sf, bw, cr = PRESETS[preset]
    return [slot_frequency(region, preset, slot=i + 1)["freq_hz"] for i in range(num_channels(region, bw))]


# ================================================================================================ keys / channels
def expand_psk(psk) -> bytes:
    """PSK as configured ('AQ==' base64 / hex / bytes) -> raw AES key (16 or 32 bytes) or b'' (no encryption).
    A single byte N (N>=1) means 'the default key with its last byte increased by N-1'."""
    import base64
    if isinstance(psk, str):
        s = psk.strip()
        if s.lower().startswith("0x"):
            raw = bytes.fromhex(s[2:])
        elif len(s) in (32, 64) and all(c in "0123456789abcdefABCDEF" for c in s):
            raw = bytes.fromhex(s)                                    # 16 / 32 byte key as hex (never valid AES-length base64)
        else:
            try:
                raw = base64.b64decode(s, validate=True)
            except Exception:
                raw = bytes.fromhex(s)
    else:
        raw = bytes(psk)
    if len(raw) == 0:
        return b""
    if len(raw) == 1:
        if raw[0] == 0:
            return b""
        return DEFAULT_PSK[:15] + bytes([(DEFAULT_PSK[15] + raw[0] - 1) & 0xFF])
    if len(raw) < 16:
        raw = raw + bytes(16 - len(raw))
    elif 16 < len(raw) < 32:
        raw = raw + bytes(32 - len(raw))
    if len(raw) not in (16, 32):
        raise ValueError("PSK must be 0, 1, 16 or 32 bytes")
    return raw


def channel_hash(name: str, key: bytes) -> int:
    """8-bit channel hash carried in the header = XOR of all name bytes XOR all (expanded) key bytes."""
    h = 0
    for b in name.encode():
        h ^= b
    for b in key:
        h ^= b
    return h


class Channel:
    def __init__(self, name: str, psk="AQ==") -> None:
        self.name = name
        self.key = expand_psk(psk)
        self.hash = channel_hash(name, self.key)


def default_channels() -> list:
    """The public default channels: every preset name with the default key."""
    return [Channel(n, "AQ==") for n in PRESETS]


# ================================================================================================ protobuf reader
def read_varint(b: bytes, i: int):
    v = shift = 0
    while True:
        if i >= len(b) or shift > 63:
            raise ValueError("bad varint")
        c = b[i]
        i += 1
        v |= (c & 0x7F) << shift
        if not c & 0x80:
            return v, i
        shift += 7


def read_fields(b: bytes) -> list:
    """Wire-format walk -> [(field_number, wire_type, value)]; value is int, bytes (wt 2) or raw bytes for fixed (wt 1/5).
    Raises ValueError on malformed input."""
    out, i = [], 0
    while i < len(b):
        key, i = read_varint(b, i)
        fn, wt = key >> 3, key & 7
        if fn == 0:
            raise ValueError("field number 0")
        if wt == 0:
            v, i = read_varint(b, i)
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        elif wt == 2:
            ln, i = read_varint(b, i)
            v, i = b[i:i + ln], i + ln
            if len(v) != ln:
                raise ValueError("truncated length-delimited field")
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        if wt in (1, 5) and len(v) != (8 if wt == 1 else 4):
            raise ValueError("truncated fixed field")
        out.append((fn, wt, v))
    return out


def _zig(v: int) -> int:
    return (v >> 1) ^ -(v & 1)


def _s32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


class _Msg:
    """Typed view of a protobuf message from a {field: (name, type)} schema. Types: u32 i32 s32 u64 bool str bytes
    f32 (float) fx32 (fixed32 u) sfx32 (sfixed32) enum, ('msg', schema), ('rep', type)."""

    @staticmethod
    def decode(b: bytes, schema: dict) -> dict:
        out: dict = {}
        unknown = []
        for fn, wt, v in read_fields(b):
            sc = schema.get(fn)
            if sc is None:
                unknown.append(raw_field(fn, wt, v))
                continue
            name, typ = sc
            rep = isinstance(typ, tuple) and typ[0] == "rep"
            t = typ[1] if rep else typ
            val = _Msg.value(wt, v, t)
            if rep:
                if isinstance(val, list):
                    out.setdefault(name, []).extend(val)
                else:
                    out.setdefault(name, []).append(val)
            else:
                out[name] = val
        if unknown:
            out["_unknown"] = unknown
        return out

    @staticmethod
    def value(wt, v, t):
        if isinstance(t, tuple) and t[0] == "msg":
            return _Msg.decode(v, t[1]) if wt == 2 else v
        if t == "str":
            return v.decode("utf-8", "replace") if wt == 2 else v
        if t == "bytes":
            return v
        if t in ("u32", "u64", "enum"):
            if wt == 2:                                              # packed repeated
                i, vals = 0, []
                while i < len(v):
                    x, i = read_varint(v, i)
                    vals.append(x)
                return vals
            return v
        if t == "i32":
            if wt == 2:
                i, vals = 0, []
                while i < len(v):
                    x, i = read_varint(v, i)
                    vals.append(_s32(x))
                return vals
            return _s32(v)
        if t == "s32":
            return _zig(v)
        if t == "bool":
            return bool(v)
        if t == "f32":
            if wt == 2:
                return list(struct.unpack("<%df" % (len(v) // 4), v))
            return round(struct.unpack("<f", v)[0], 6)
        if t == "fx32":
            if wt == 2:
                return list(struct.unpack("<%dI" % (len(v) // 4), v))
            return struct.unpack("<I", v)[0]
        if t == "sfx32":
            return struct.unpack("<i", v)[0]
        return v


def raw_field(fn: int, wt: int, v) -> dict:
    """Generic tree node for an unknown field; length-delimited values are probed as nested messages / text."""
    d = {"field": fn, "wire": ("varint", "fixed64", "bytes", None, None, "fixed32")[wt]}
    if wt == 0:
        d["value"] = v
    elif wt in (1, 5):
        d["hex"] = v.hex()
        d["value"] = int.from_bytes(v, "little")
    else:
        d["hex"] = v.hex()
        try:
            s = v.decode("utf-8")
            if s and all(c.isprintable() for c in s):
                d["text"] = s
        except UnicodeDecodeError:
            pass
        if v and "text" not in d:
            try:
                sub = read_fields(v)
                if sub and len(v) > 1:
                    d["fields"] = [raw_field(*t) for t in sub]
            except ValueError:
                pass
    return d


def field_tree(b: bytes) -> list:
    try:
        return [raw_field(*t) for t in read_fields(b)]
    except ValueError:
        return []


# ---- encoder (used by tests and demo traffic)
def pb_varint(v: int) -> bytes:
    v &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def pb(fn: int, kind: str, v) -> bytes:
    """Encode one field. kind: varint, bytes, str, fixed32, sfixed32, float, sint32, bool."""
    if kind in ("varint", "bool"):
        return pb_varint(fn << 3) + pb_varint(int(v))
    if kind == "sint32":
        return pb_varint(fn << 3) + pb_varint(((v << 1) ^ (v >> 31)) & 0xFFFFFFFF)
    if kind in ("bytes", "str"):
        b = v.encode() if isinstance(v, str) else bytes(v)
        return pb_varint(fn << 3 | 2) + pb_varint(len(b)) + b
    if kind == "fixed32":
        return pb_varint(fn << 3 | 5) + struct.pack("<I", v)
    if kind == "sfixed32":
        return pb_varint(fn << 3 | 5) + struct.pack("<i", v)
    if kind == "float":
        return pb_varint(fn << 3 | 5) + struct.pack("<f", v)
    raise ValueError(kind)


# ================================================================================================ schemas (field numbers)
PORTNUMS = {0: "UNKNOWN_APP", 1: "TEXT_MESSAGE_APP", 2: "REMOTE_HARDWARE_APP", 3: "POSITION_APP", 4: "NODEINFO_APP",
            5: "ROUTING_APP", 6: "ADMIN_APP", 7: "TEXT_MESSAGE_COMPRESSED_APP", 8: "WAYPOINT_APP", 9: "AUDIO_APP",
            10: "DETECTION_SENSOR_APP", 11: "ALERT_APP", 12: "KEY_VERIFICATION_APP", 13: "REMOTE_SHELL_APP",
            32: "REPLY_APP", 33: "IP_TUNNEL_APP", 34: "PAXCOUNTER_APP", 35: "STORE_FORWARD_PLUSPLUS_APP",
            36: "NODE_STATUS_APP", 37: "MESH_BEACON_APP", 38: "PAGING_APP", 64: "SERIAL_APP", 65: "STORE_FORWARD_APP",
            66: "RANGE_TEST_APP", 67: "TELEMETRY_APP", 68: "ZPS_APP", 69: "SIMULATOR_APP", 70: "TRACEROUTE_APP",
            71: "NEIGHBORINFO_APP", 72: "ATAK_PLUGIN", 73: "MAP_REPORT_APP", 74: "POWERSTRESS_APP",
            75: "LORAWAN_BRIDGE", 76: "RETICULUM_TUNNEL_APP", 77: "CAYENNE_APP", 78: "ATAK_PLUGIN_V2",
            79: "LORA_OTA_APP", 112: "GROUPALARM_APP", 256: "PRIVATE_APP", 257: "ATAK_FORWARDER"}

HW_MODELS = {0: "UNSET", 1: "TLORA_V2", 2: "TLORA_V1", 3: "TLORA_V2_1_1P6", 4: "TBEAM", 5: "HELTEC_V2_0", 6: "TBEAM_V0P7",
             7: "T_ECHO", 8: "TLORA_V1_1P3", 9: "RAK4631", 10: "HELTEC_V2_1", 11: "HELTEC_V1", 12: "LILYGO_TBEAM_S3_CORE",
             13: "RAK11200", 14: "NANO_G1", 15: "TLORA_V2_1_1P8", 16: "TLORA_T3_S3", 17: "NANO_G1_EXPLORER",
             18: "NANO_G2_ULTRA", 25: "STATION_G1", 26: "RAK11310", 31: "STATION_G2", 33: "T_ECHO_PLUS", 37: "PORTDUINO",
             39: "DIY_V1", 41: "DR_DEV", 42: "M5STACK", 43: "HELTEC_V3", 44: "HELTEC_WSL_V3", 47: "RPI_PICO",
             48: "HELTEC_WIRELESS_TRACKER", 49: "HELTEC_WIRELESS_PAPER", 50: "T_DECK", 51: "T_WATCH_S3",
             52: "PICOMPUTER_S3", 53: "HELTEC_HT62", 54: "EBYTE_ESP32_S3", 55: "ESP32_S3_PICO", 69: "HELTEC_MESH_NODE_T114",
             70: "SENSECAP_INDICATOR", 71: "TRACKER_T1000_E", 72: "RAK3172", 73: "WIO_E5", 80: "M5STACK_CORES3",
             81: "SEEED_XIAO_S3", 89: "THINKNODE_M1", 90: "THINKNODE_M2", 110: "HELTEC_V4", 255: "PRIVATE_HW"}
ROLES = {0: "CLIENT", 1: "CLIENT_MUTE", 2: "ROUTER", 3: "ROUTER_CLIENT", 4: "REPEATER", 5: "TRACKER", 6: "SENSOR", 7: "TAK",
         8: "CLIENT_HIDDEN", 9: "LOST_AND_FOUND", 10: "TAK_TRACKER", 11: "ROUTER_LATE", 12: "CLIENT_BASE"}
ROUTING_ERRORS = {0: "NONE", 1: "NO_ROUTE", 2: "GOT_NAK", 3: "TIMEOUT", 4: "NO_INTERFACE", 5: "MAX_RETRANSMIT",
                  6: "NO_CHANNEL", 7: "TOO_LARGE", 8: "NO_RESPONSE", 9: "DUTY_CYCLE_LIMIT", 32: "BAD_REQUEST",
                  33: "NOT_AUTHORIZED", 34: "PKI_FAILED", 35: "PKI_UNKNOWN_PUBKEY", 36: "ADMIN_BAD_SESSION_KEY",
                  37: "ADMIN_PUBLIC_KEY_UNAUTHORIZED", 38: "RATE_LIMIT_EXCEEDED", 39: "PKI_SEND_FAIL_PUBLIC_KEY"}

S_DATA = {1: ("portnum", "enum"), 2: ("payload", "bytes"), 3: ("want_response", "bool"), 4: ("dest", "fx32"),
          5: ("source", "fx32"), 6: ("request_id", "fx32"), 7: ("reply_id", "fx32"), 8: ("emoji", "fx32"),
          9: ("bitfield", "u32")}
S_POSITION = {1: ("latitude_i", "sfx32"), 2: ("longitude_i", "sfx32"), 3: ("altitude", "i32"), 4: ("time", "fx32"),
              5: ("location_source", "enum"), 6: ("altitude_source", "enum"), 7: ("timestamp", "fx32"),
              8: ("timestamp_millis_adjust", "i32"), 9: ("altitude_hae", "s32"), 10: ("altitude_geoidal_separation", "s32"),
              11: ("PDOP", "u32"), 12: ("HDOP", "u32"), 13: ("VDOP", "u32"), 14: ("gps_accuracy", "u32"),
              15: ("ground_speed", "u32"), 16: ("ground_track", "u32"), 17: ("fix_quality", "u32"), 18: ("fix_type", "u32"),
              19: ("sats_in_view", "u32"), 20: ("sensor_id", "u32"), 21: ("next_update", "u32"), 22: ("seq_number", "u32"),
              23: ("precision_bits", "u32")}
S_USER = {1: ("id", "str"), 2: ("long_name", "str"), 3: ("short_name", "str"), 4: ("macaddr", "bytes"),
          5: ("hw_model", "enum"), 6: ("is_licensed", "bool"), 7: ("role", "enum"), 8: ("public_key", "bytes"),
          9: ("is_unmessagable", "bool")}
S_DEVMET = {1: ("battery_level", "u32"), 2: ("voltage", "f32"), 3: ("channel_utilization", "f32"),
            4: ("air_util_tx", "f32"), 5: ("uptime_seconds", "u32")}
S_ENVMET = {1: ("temperature", "f32"), 2: ("relative_humidity", "f32"), 3: ("barometric_pressure", "f32"),
            4: ("gas_resistance", "f32"), 5: ("voltage", "f32"), 6: ("current", "f32"), 7: ("iaq", "u32"),
            8: ("distance", "f32"), 9: ("lux", "f32"), 10: ("white_lux", "f32"), 11: ("ir_lux", "f32"),
            12: ("uv_lux", "f32"), 13: ("wind_direction", "u32"), 14: ("wind_speed", "f32"), 15: ("weight", "f32"),
            16: ("wind_gust", "f32"), 17: ("wind_lull", "f32")}
S_TELEMETRY = {1: ("time", "fx32"), 2: ("device_metrics", ("msg", S_DEVMET)), 3: ("environment_metrics", ("msg", S_ENVMET))}
S_ROUTEDISC = {1: ("route", ("rep", "fx32")), 2: ("snr_towards", ("rep", "i32")), 3: ("route_back", ("rep", "fx32")),
               4: ("snr_back", ("rep", "i32"))}
S_ROUTING = {1: ("route_request", ("msg", S_ROUTEDISC)), 2: ("route_reply", ("msg", S_ROUTEDISC)), 3: ("error_reason", "enum"),
             4: ("ack_proof", "bytes")}
S_NEIGHBOR = {1: ("node_id", "u32"), 2: ("snr", "f32"), 3: ("last_rx_time", "fx32"), 4: ("node_broadcast_interval_secs", "u32")}
S_NEIGHBORINFO = {1: ("node_id", "u32"), 2: ("last_sent_by_id", "u32"), 3: ("node_broadcast_interval_secs", "u32"),
                  4: ("neighbors", ("rep", ("msg", S_NEIGHBOR)))}
S_MAPREPORT = {1: ("long_name", "str"), 2: ("short_name", "str"), 3: ("role", "enum"), 4: ("hw_model", "enum"),
               5: ("firmware_version", "str"), 6: ("region", "enum"), 7: ("modem_preset", "enum"),
               8: ("has_default_channel", "bool"), 9: ("latitude_i", "sfx32"), 10: ("longitude_i", "sfx32"),
               11: ("altitude", "i32"), 12: ("position_precision", "u32"), 13: ("num_online_local_nodes", "u32"),
               14: ("has_opted_report_location", "bool")}


def node_id_str(n: int) -> str:
    return f"!{n & 0xFFFFFFFF:08x}"


def parse_data(b: bytes) -> dict:
    """Decode a ``Data`` message and its payload for the known ports. Raises ValueError if ``b`` is not protobuf."""
    d = _Msg.decode(b, S_DATA)
    port = d.get("portnum", 0)
    d["portnum_name"] = PORTNUMS.get(port, f"PORT_{port}")
    pl = d.get("payload", b"")
    d["payload_hex"] = pl.hex()
    dec = None
    try:
        if port == 1:
            dec = {"text": pl.decode("utf-8", "replace")}
        elif port == 3:
            dec = _Msg.decode(pl, S_POSITION)
            if "latitude_i" in dec:
                dec["latitude"] = dec["latitude_i"] * 1e-7
            if "longitude_i" in dec:
                dec["longitude"] = dec["longitude_i"] * 1e-7
        elif port == 4:
            dec = _Msg.decode(pl, S_USER)
            if "macaddr" in dec:
                dec["macaddr"] = dec["macaddr"].hex(":")
            if "public_key" in dec:
                dec["public_key"] = dec["public_key"].hex()
            if "hw_model" in dec:
                dec["hw_model_name"] = HW_MODELS.get(dec["hw_model"], f"HW_{dec['hw_model']}")
            if "role" in dec:
                dec["role_name"] = ROLES.get(dec["role"], f"ROLE_{dec['role']}")
        elif port == 67:
            dec = _Msg.decode(pl, S_TELEMETRY)
        elif port in (5, 70):
            dec = _Msg.decode(pl, S_ROUTING) if port == 5 else _Msg.decode(pl, S_ROUTEDISC)
            if "error_reason" in dec:
                dec["error_name"] = ROUTING_ERRORS.get(dec["error_reason"], f"ERR_{dec['error_reason']}")
            for k in ("route", "route_back"):
                if k in dec:
                    dec[k] = [node_id_str(x) for x in dec[k]]
            if port == 70:
                dec["snr_towards_db"] = [x / 4.0 for x in dec.get("snr_towards", [])]
                dec["snr_back_db"] = [x / 4.0 for x in dec.get("snr_back", [])]
            for k in ("route_request", "route_reply"):
                if k in dec and isinstance(dec[k], dict):
                    dec[k]["route"] = [node_id_str(x) for x in dec[k].get("route", [])]
        elif port == 71:
            dec = _Msg.decode(pl, S_NEIGHBORINFO)
        elif port == 73:
            dec = _Msg.decode(pl, S_MAPREPORT)
            if "latitude_i" in dec:
                dec["latitude"] = dec["latitude_i"] * 1e-7
            if "longitude_i" in dec:
                dec["longitude"] = dec["longitude_i"] * 1e-7
        elif port == 6:
            dec = {"note": "AdminMessage (not decoded: configuration/command traffic)", "fields": field_tree(pl)}
    except ValueError as e:
        dec = {"error": f"payload did not parse as {d['portnum_name']}: {e}", "fields": field_tree(pl)}
    if dec is None:
        dec = {"fields": field_tree(pl)}
    d["decoded"] = dec
    return d


def plausible_data(b: bytes) -> bool:
    """Heuristic after a trial decryption: valid protobuf Data with a known portnum, a payload and no unknown fields."""
    try:
        d = _Msg.decode(b, S_DATA)
    except (ValueError, struct.error):
        return False
    return d.get("portnum") in PORTNUMS and "payload" in d and not d.get("_unknown")


# ================================================================================================ packet
FLAG_HOP_LIMIT, FLAG_WANT_ACK, FLAG_VIA_MQTT, FLAG_HOP_START = 0x07, 0x08, 0x10, 0xE0
BROADCAST = 0xFFFFFFFF


def build_packet(dest: int, sender: int, packet_id: int, data: bytes, key: bytes, channel_hash_: int, *,
                 hop_limit: int = 3, hop_start: int = 3, want_ack: bool = False, via_mqtt: bool = False,
                 next_hop: int = 0, relay: int = 0) -> bytes:
    """Build an on-air Meshtastic frame (header + AES-CTR encrypted Data)."""
    flags = (hop_limit & 7) | (0x08 if want_ack else 0) | (0x10 if via_mqtt else 0) | ((hop_start & 7) << 5)
    hdr = struct.pack("<IIIBBBB", dest, sender, packet_id, flags, channel_hash_, next_hop, relay)
    return hdr + (aes_ctr(key, _nonce(packet_id, sender), data) if key else data)


def _nonce(packet_id: int, sender: int) -> bytes:
    return struct.pack("<QI", packet_id & 0xFFFFFFFF, sender) + bytes(4)


def parse_header(p: bytes) -> Optional[dict]:
    if len(p) < 16:
        return None
    dest, sender, pid, flags, ch, nh, rl = struct.unpack("<IIIBBBB", p[:16])
    hl, hs = flags & 7, (flags >> 5) & 7
    return {"dest": dest, "dest_str": "broadcast" if dest == BROADCAST else node_id_str(dest), "sender": sender,
            "sender_str": node_id_str(sender), "packet_id": pid, "flags": flags, "hop_limit": hl, "hop_start": hs,
            "hops_away": (hs - hl) if hs >= hl and hs > 0 else None, "want_ack": bool(flags & 8),
            "via_mqtt": bool(flags & 0x10), "channel_hash": ch, "next_hop": nh, "relay_node": rl,
            "payload_len": len(p) - 16}


def parse(p: bytes, channels: Optional[list] = None) -> Optional[dict]:
    """Layered decode of one Meshtastic frame. ``channels``: list of :class:`Channel` (user channels first); the public
    default channels are always appended. Returns None if shorter than the 16-byte header."""
    h = parse_header(bytes(p))
    if h is None:
        return None
    body = bytes(p[16:])
    out = {"header": h, "encrypted_hex": body.hex(), "status": "no matching channel (hash %02X)" % h["channel_hash"],
           "decrypted": False}
    if not body:
        return out
    cands = [c for c in (list(channels or []) + default_channels()) if c.hash == h["channel_hash"]]
    if h["channel_hash"] == 0:
        out["status"] = "channel hash 0: probably a PKI-encrypted direct message (not decryptable here)"
    for ch in cands:
        if not ch.key:
            pt = body
        else:
            pt = aes_ctr(ch.key, _nonce(h["packet_id"], h["sender"]), body)
        try:
            if not plausible_data(pt):
                continue
            data = parse_data(pt)
        except (ValueError, struct.error):
            continue
        out.update(decrypted=True, channel=ch.name, data=data, status="decrypted with channel '%s'" % ch.name)
        return out
    if cands:
        out["status"] = "hash matches channel(s) %s but the key did not decrypt to valid protobuf" % [c.name for c in cands]
    return out


# ================================================================================================ mesh view
class MeshView:
    """Nodes seen / last heard / hops / packet rate / text log, fed with :func:`parse` results."""

    def __init__(self, max_texts: int = 200) -> None:
        self.nodes: dict = {}
        self.texts: list = []
        self.max_texts = max_texts

    def update(self, res: dict, t: float, snr_db: Optional[float] = None, rssi: Optional[float] = None) -> None:
        h = res["header"]
        n = self.nodes.setdefault(h["sender"], {"id": h["sender_str"], "packets": 0, "first": t, "times": []})
        n["packets"] += 1
        n["last_heard"] = t
        n["times"] = (n["times"] + [t])[-60:]
        n["hops_away"] = h["hops_away"]
        n["via_mqtt"] = h["via_mqtt"]
        n["relay_node"] = h["relay_node"]
        if snr_db is not None:
            n["snr_db"] = snr_db
        d = res.get("data")
        if not d:
            return
        n["last_port"] = d["portnum_name"]
        dec = d["decoded"]
        if d["portnum"] == 4 and "long_name" in dec:
            n.update(long_name=dec.get("long_name"), short_name=dec.get("short_name"), hw=dec.get("hw_model_name"))
        elif d["portnum"] == 3 and "latitude" in dec:
            n.update(lat=dec["latitude"], lon=dec["longitude"], alt=dec.get("altitude"))
        elif d["portnum"] == 67 and "device_metrics" in dec:
            n["battery"] = dec["device_metrics"].get("battery_level")
        elif d["portnum"] == 1:
            self.texts.append({"t": t, "from": h["sender_str"], "to": h["dest_str"], "text": dec["text"],
                               "channel": res.get("channel"), "hops_away": h["hops_away"]})
            del self.texts[:-self.max_texts]

    def snapshot(self, now: float) -> dict:
        rows = []
        for k, n in self.nodes.items():
            ts = [x for x in n["times"] if now - x <= 600]
            rows.append({**{x: v for x, v in n.items() if x != "times"}, "node": k,
                         "age_s": round(now - n["last_heard"], 1), "pkts_per_min": round(len(ts) / 10.0, 2)})
        rows.sort(key=lambda r: r["age_s"])
        return {"nodes": rows, "texts": list(self.texts)}
