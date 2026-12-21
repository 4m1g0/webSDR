"""Table-driven TETRA MAC / LLC / MLE / CMCE parsing (downlink, plus DMO sync PDUs).

Port of the rule tables of the MIT-licensed SDR-Tetra-Plugin. A rule is
(name, bit length, kind, a, b, c); `parse_params` walks a rule list over a bit buffer and fills a dict.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

# rule kinds
DIRECT, OPTIONS, PRESENCE, MORE, SWITCH, SWITCH_NOT, JUMP, JUMP_NOT = range(8)


def R(name, n):
    return (name, n, DIRECT, 0, 0, 0)


def OPT(name="opt"):
    return (name, 1, OPTIONS, 0, 0, 0)


def PRES(skip, name="p"):
    return (name, 1, PRESENCE, skip, 0, 0)


def MORE_BIT():
    return ("more", 1, MORE, 0, 0, 0)


def SW(name, n, cond, val):
    return (name, n, SWITCH, cond, val, 0)


def SWN(name, n, cond, val):
    return (name, n, SWITCH_NOT, cond, val, 0)


def JN(cond, val, skip):
    return ("_", 0, JUMP_NOT, cond, val, skip)


def bits_to_int(bits: np.ndarray, offset: int, length: int) -> int:
    v = 0
    for b in bits[offset:offset + length]:
        v = (v << 1) | int(b)
    return v


def parse_params(bits: np.ndarray, offset: int, rules, out: dict, limit: int | None = None) -> int:
    limit = len(bits) if limit is None else min(limit, len(bits))
    skip = 0
    for name, n, kind, a, b, c in rules:
        if offset >= limit:
            out.setdefault("out_of_buffer", 1)
            return offset
        if skip:
            skip -= 1
            continue
        value = bits_to_int(bits, offset, n)
        if kind == DIRECT:
            if name != "reserved":
                out[name] = value
            offset += n
        elif kind == OPTIONS:
            offset += n
            if value == 0:
                return offset
        elif kind == PRESENCE:
            if value == 0:
                skip = a
            offset += n
        elif kind == MORE:
            return offset + n
        elif kind == SWITCH:
            if out.get(a, 0) == b:
                if name != "reserved":
                    out[name] = value
                offset += n
        elif kind == SWITCH_NOT:
            if out.get(a, 0) != b:
                if name != "reserved":
                    out[name] = value
                offset += n
        elif kind == JUMP:
            if out.get(a, 0) == b:
                skip = c
        elif kind == JUMP_NOT:
            if out.get(a, 0) != b:
                skip = c
    return offset


# ----------------------------------------------------------------------------------------- rule tables

SYNC_TMO = [R("colour_code", 6), R("timeslot", 2), R("frame", 5), R("multiframe", 6), R("sharing_mode", 2),
            R("ts_reserved_frames", 3), R("uplane_dtx", 1), R("frame18_extension", 1), R("reserved", 1),
            R("mcc", 10), R("mnc", 14), R("neighbour_cell_broadcast", 2), R("cell_service_level", 2),
            R("late_entry_info", 1)]

DMAC_SYNC_SCH_S = [R("communication_type", 2), R("master_slave_link", 1), R("gateway_msg", 1),
                   R("ab_channel_usage", 2), R("timeslot", 2), R("frame", 5), R("air_interface_encryption", 2),
                   R("reserved", 39)]

DMAC_SYNC_SCH_H = [R("repeater_address", 10), R("fill_bit", 1), R("fragmentation_flag", 1),
                   SW("number_of_slots", 4, "fragmentation_flag", 1), R("frame_countdown", 2),
                   R("dst_address_type", 2), SWN("dst_address", 24, "dst_address_type", 2),
                   R("src_address_type", 2), SWN("src_address", 24, "src_address_type", 2),
                   R("mcc", 10), R("mnc", 14), R("message_type", 5)]

SYSINFO = [R("main_carrier", 12), R("frequency_band", 4), R("offset", 2), R("duplex_spacing", 3),
           R("reverse_operation", 1), R("number_common_sc", 2), R("ms_txpwr_max_cell", 3),
           R("rxlevel_access_min", 4), R("access_parameter", 4), R("radio_downlink_timeout", 4),
           R("hyperframe_or_key_flag", 1), SW("hyperframe", 16, "hyperframe_or_key_flag", 0),
           SW("cipher_key", 16, "hyperframe_or_key_flag", 1), R("optional_field_flag", 2),
           SW("optional_value", 20, "optional_field_flag", 0), SW("optional_value", 20, "optional_field_flag", 1),
           SW("optional_value", 20, "optional_field_flag", 2),
           SW("auth_required", 1, "optional_field_flag", 3), SW("sec_class1", 1, "optional_field_flag", 3),
           SW("sec_class3", 1, "optional_field_flag", 3), SW("optional_value", 17, "optional_field_flag", 3),
           R("location_area", 14), R("subscriber_class", 16), R("registration_required", 1),
           R("deregistration_required", 1), R("priority_cell", 1), R("no_minimum_mode", 1),
           R("migration_supported", 1), R("system_wide_services", 1), R("voice_service", 1),
           R("circuit_data_service", 1), R("reserved", 1), R("sndcp_service", 1),
           R("air_interface_encryption", 1), R("advanced_link", 1)]

ACCESS_DEFINE = [R("common_or_assigned", 1), R("access_code", 2), R("imm", 4), R("wt", 4), R("nu", 4),
                 R("frame_length_factor", 1), R("timeslot_pointer", 4), R("minimum_priority", 3),
                 R("optional_field_flag", 2), SW("subscriber_class", 16, "optional_field_flag", 1),
                 SW("gssi", 24, "optional_field_flag", 2), R("filler_bits", 3)]

MAC_RESOURCE = [R("fill_bit", 1), R("position_of_grant", 1), R("encryption_mode", 2), R("random_access_flag", 1),
                R("length_indication", 6), R("address_type", 3),
                SW("ssi", 24, "address_type", 1), SW("event_label", 10, "address_type", 2),
                SW("ussi", 24, "address_type", 3), SW("smi", 24, "address_type", 4),
                SW("ssi", 24, "address_type", 5), SW("event_label", 10, "address_type", 5),
                SW("ssi", 24, "address_type", 6), SW("usage", 6, "address_type", 6),
                SW("smi", 24, "address_type", 7), SW("event_label", 10, "address_type", 7),
                PRES(1), R("power_control_element", 4), PRES(1), R("slot_granting_element", 8)]

MAC_END = [R("fill_bit", 1), R("position_of_grant", 1), R("length_indication", 6), PRES(1),
           R("slot_granting_element", 8)]

CHANNEL_ALLOCATION = [
    OPT("channel_allocation_flag"), R("allocation_type", 2), R("timeslot_assigned", 4),
    R("uplink_downlink_assigned", 2), R("clch_permission", 1), R("cell_change_flag", 1),
    R("carrier_number", 12), PRES(4), R("ext_frequency_band", 4), R("ext_offset", 2),
    R("ext_duplex_spacing", 3), R("ext_reverse_operation", 1), R("monitoring_pattern", 2),
    SW("frame18_monitoring_pattern", 2, "monitoring_pattern", 0),
    JN("uplink_downlink_assigned", 0, 99),
]

DMAC_DATA = [R("fill_bit", 1), R("second_half_slot_stolen", 1), R("fragmentation_flag", 1), R("null_pdu", 1),
             R("frame_countdown", 2), R("air_interface_encryption", 2), R("dst_address_type", 2),
             SWN("dst_address", 24, "dst_address_type", 2), R("src_address_type", 2),
             SWN("src_address", 24, "src_address_type", 2), R("mcc", 10), R("mnc", 14), R("message_type", 5)]

D_SETUP = [R("call_id", 14), R("call_timeout", 4), R("hook_method", 1), R("simplex_duplex", 1),
           R("circuit_mode_type", 3), R("encryption_flag", 1), R("communication_type", 2),
           SWN("slots_per_frame", 2, "circuit_mode_type", 0), SW("speech_service", 2, "circuit_mode_type", 0),
           R("transmission_grant", 2), R("transmission_request_permission", 1), R("call_priority", 4),
           OPT(), PRES(1), R("notification_indicator", 6), PRES(1), R("temporary_address", 24), PRES(3),
           R("calling_party_type", 2), R("calling_party_ssi", 24),
           SW("calling_party_ext", 24, "calling_party_type", 2), MORE_BIT()]

D_CONNECT = [R("call_id", 14), R("call_timeout", 4), R("hook_method", 1), R("simplex_duplex", 1),
             R("transmission_grant", 2), R("transmission_request_permission", 1), R("call_ownership", 1),
             OPT(), PRES(1), R("call_priority", 4), PRES(5), R("circuit_mode_type", 3),
             R("encryption_flag", 1), R("communication_type", 2),
             SWN("slots_per_frame", 2, "circuit_mode_type", 0), SW("speech_service", 2, "circuit_mode_type", 0),
             PRES(1), R("temporary_address", 24), PRES(1), R("notification_indicator", 6), MORE_BIT()]

D_TX_GRANTED = [R("call_id", 14), R("transmission_grant", 2), R("transmission_request_permission", 1),
                R("encryption_control", 1), R("reserved", 1), OPT(), PRES(1), R("notification_indicator", 6),
                PRES(3), R("transmitting_party_type", 2), R("transmitting_party_ssi", 24),
                SW("transmitting_party_ext", 24, "transmitting_party_type", 2), MORE_BIT()]

D_TX_CEASED = [R("call_id", 14), R("transmission_request_permission", 1), OPT(), PRES(1),
               R("notification_indicator", 6), MORE_BIT()]

D_RELEASE = [R("call_id", 14), R("disconnect_cause", 5), OPT(), PRES(1), R("notification_indicator", 6),
             MORE_BIT()]

D_SDS_DATA = [R("calling_party_type", 2), R("calling_party_ssi", 24),
              SW("calling_party_ext", 24, "calling_party_type", 2), R("short_data_type", 2),
              SW("udata16", 16, "short_data_type", 0), SW("udata32", 32, "short_data_type", 1),
              SW("udata64a", 32, "short_data_type", 2), SW("udata64b", 32, "short_data_type", 2),
              SW("udata_length", 11, "short_data_type", 3)]

SDS_SIMPLE_TEXT = [R("timestamp_used", 1), R("text_coding_scheme", 7),
                   SW("timeframe_type", 2, "timestamp_used", 1), SW("reserved", 2, "timestamp_used", 1),
                   SW("month", 4, "timestamp_used", 1), SW("day", 5, "timestamp_used", 1),
                   SW("hour", 5, "timestamp_used", 1), SW("minute", 6, "timestamp_used", 1)]

# ----------------------------------------------------------------------------------------- name tables

MAC_PDU = {0: "MAC-RESOURCE", 1: "MAC-FRAG/END", 2: "MAC-BROADCAST", 3: "MAC-U-SIGNAL"}
LLC_PDU = {0: "BL-ADATA", 1: "BL-DATA", 2: "BL-UDATA", 3: "BL-ACK", 4: "BL-ADATA+FCS", 5: "BL-DATA+FCS",
           6: "BL-UDATA+FCS", 7: "BL-ACK+FCS"}
MLE_PDU = {1: "MM", 2: "CMCE", 3: "reserved", 4: "SNDCP", 5: "MLE", 6: "TETRA-mgmt", 7: "testing"}
CMCE = {0: "D-ALERT", 1: "D-CALL-PROCEEDING", 2: "D-CONNECT", 3: "D-CONNECT-ACK", 4: "D-DISCONNECT",
        5: "D-INFO", 6: "D-RELEASE", 7: "D-SETUP", 8: "D-STATUS", 9: "D-TX-CEASED", 10: "D-TX-CONTINUE",
        11: "D-TX-GRANTED", 12: "D-TX-WAIT", 13: "D-TX-INTERRUPT", 14: "D-CALL-RESTORE", 15: "D-SDS-DATA",
        16: "D-FACILITY"}
COMM_TYPE = {0: "point-to-point", 1: "point-to-multipoint (group)", 2: "point-to-multipoint ack", 3: "broadcast"}
DMAC_MSG = {0: "DM-RESERVED", 1: "DM-SETUP", 2: "DM-SETUP PRES", 3: "DM-CONNECT", 4: "DM-DISCONNECT",
            5: "DM-CONNECT ACK", 6: "DM-OCCUPIED", 7: "DM-RELEASE", 8: "DM-TX CEASED", 9: "DM-TX REQUEST",
            10: "DM-TX ACCEPT", 11: "DM-PREEMPT", 12: "DM-PRE ACCEPT", 13: "DM-REJECT", 14: "DM-INFO",
            15: "DM-SDS UDATA", 16: "DM-SDS DATA", 17: "DM-SDS ACK", 18: "DM-GW-AVAILABLE"}

_TEXT_CODECS = {1: "iso-8859-1", 2: "iso-8859-2", 3: "iso-8859-3", 4: "iso-8859-4", 5: "iso-8859-5",
                6: "iso-8859-6", 7: "iso-8859-7", 8: "iso-8859-8", 9: "iso-8859-9", 10: "iso-8859-10",
                11: "iso-8859-13", 12: "iso-8859-14", 13: "iso-8859-15", 14: "cp437", 15: "cp737",
                16: "cp850", 17: "cp852", 18: "cp855", 19: "cp857", 20: "cp860", 21: "cp861", 22: "cp863",
                23: "cp865", 24: "cp866", 25: "cp869"}


def band_frequency(band: int, carrier: int, offset: int) -> int:
    f = band * 100_000_000 + carrier * 25_000
    return f + {0: 0, 1: 6250, 2: -6250, 3: 12500}[offset]


# ----------------------------------------------------------------------------------------- parser

@dataclass
class Pdu:
    """One parsed MAC PDU (or sync/AACH info) ready for display."""
    kind: str
    fields: dict = field(default_factory=dict)
    text: str = ""


def _strip_fill(bits: np.ndarray, start: int, end: int) -> int:
    """Length of payload once the fill bits (a '1' followed by zeros) are removed."""
    pos = end - 1
    while pos > start and bits[pos] == 0:
        pos -= 1
    return pos - start


def crc32_fcs_ok(bits: np.ndarray) -> bool:
    lfsr = 0xFFFFFFFF
    for b in bits:
        x = int(b) ^ (lfsr & 1)
        lfsr >>= 1
        if x:
            lfsr ^= 0xEDB88320
    return lfsr == 0xDEBB20E3


class MacParser:
    """Stateful: keeps per-timeslot fragment buffers (MAC-RESOURCE start + MAC-FRAG/END)."""

    def __init__(self):
        self._frag = {}

    # ---- sync ----------------------------------------------------------------------------------
    def sync_pdu(self, bits: np.ndarray) -> dict:
        out = {"system_code": bits_to_int(bits, 0, 4)}
        if out["system_code"] < 8:
            parse_params(bits, 4, SYNC_TMO, out)
            out["mode"] = "TMO"
        else:
            out["mode"] = "DMO"
            out["sync_pdu_type"] = bits_to_int(bits, 4, 2)
            if out["sync_pdu_type"] == 0:
                parse_params(bits, 6, DMAC_SYNC_SCH_S, out)
        return out

    def dmo_sync_half(self, bits: np.ndarray, sync: dict) -> dict:
        out = {}
        if sync.get("sync_pdu_type") == 0:
            parse_params(bits, 0, DMAC_SYNC_SCH_H, out)
        return out

    # ---- AACH ----------------------------------------------------------------------------------
    @staticmethod
    def aach(bits: np.ndarray, frame: int) -> dict:
        header, f1, f2 = bits_to_int(bits, 0, 2), bits_to_int(bits, 2, 6), bits_to_int(bits, 8, 6)
        kind = "common"
        if frame != 18 and header in (1, 2, 3):
            kind = {0: "unallocated", 1: "assigned", 2: "common", 3: "reserved"}.get(f1, "traffic")
        return {"header": header, "field1": f1, "field2": f2, "dl_channel": kind}

    # ---- TMO MAC -------------------------------------------------------------------------------
    def tmo_mac(self, bits: np.ndarray, timeslot: int) -> list[Pdu]:
        pdus: list[Pdu] = []
        block = 0
        length = len(bits)
        for _ in range(5):
            f: dict = {"timeslot": timeslot}
            off = block
            ptype = bits_to_int(bits, off, 2)
            off += 2
            f["mac_pdu"] = MAC_PDU[ptype]
            end = False
            if ptype == 2:  # broadcast
                sub = bits_to_int(bits, off, 2)
                off += 2
                f["broadcast_type"] = sub
                if sub == 0:
                    block = parse_params(bits, off, SYSINFO, f)
                    f["dl_frequency"] = band_frequency(f.get("frequency_band", 0), f.get("main_carrier", 0),
                                                       f.get("offset", 0))
                elif sub == 1:
                    block = parse_params(bits, off, ACCESS_DEFINE, f)
                else:
                    block = length
                    end = True
            elif ptype == 0:
                self._resource(bits, off, f, timeslot)
                block += f.get("length_indication", 0) * 8
            elif ptype == 3:
                end = True
                if length == 124:
                    f["second_half_slot_stolen"] = bits_to_int(bits, off, 1)
            else:  # MAC-FRAG / MAC-END
                is_end = bits_to_int(bits, off, 1)
                off += 1
                if not is_end:
                    f["mac_pdu"] = "MAC-FRAG"
                    self._frag_add(bits, off, timeslot, f, fragment=True)
                    end = True
                else:
                    f["mac_pdu"] = "MAC-END"
                    self._mac_end(bits, off, f, timeslot)
                    block += f.get("length_indication", 0) * 8
            null = "null_pdu" in f or "out_of_buffer" in f
            if null:
                end = True
            else:
                pdus.append(Pdu("mac", f))
            if block >= length - 16 or end:
                break
        return pdus

    def _resource(self, bits, off, f, timeslot):
        start = off - 2
        off = parse_params(bits, off, MAC_RESOURCE, f)
        li = f.get("length_indication", 0)
        f["half_slot_stolen"] = li in (62, 63)
        if 58 < li < 62 or li == 0 or f.get("address_type", 0) == 0:
            f["null_pdu"] = 1
            return
        if f.get("encryption_mode", 0) != 0:
            f["encrypted"] = True
            return
        off = parse_params(bits, off, CHANNEL_ALLOCATION, f)
        if li != 63:
            end = min(start + li * 8, len(bits))
            if f.get("fill_bit"):
                end = off + max(_strip_fill(bits, off, end), 0)
            self._llc(bits[:end], off, f)
            return
        real = min(li * 8 - (off - start), len(bits) - off)
        if f.get("fill_bit"):
            real = _strip_fill(bits, off, off + real)
        if real >= 0:
            self._frag[timeslot] = (bits[off:off + real].copy(), dict(f))
            f["fragmented_start"] = 1
        else:
            f["unknown_data"] = 1

    def _frag_add(self, bits, off, timeslot, f, fragment=False, end=None):
        if timeslot not in self._frag:
            f["null_pdu"] = 1
            return
        buf, head = self._frag[timeslot]
        if fragment:
            fill = int(bits[off])
            off += 1
        else:
            fill = 0
        stop = len(bits) if end is None else end
        real = stop - off
        if fill:
            real = _strip_fill(bits, off, stop)
        if real >= 0:
            self._frag[timeslot] = (np.concatenate([buf, bits[off:off + real]]), head)

    def _mac_end(self, bits, off, f, timeslot):
        start = off - 3
        off = parse_params(bits, off, MAC_END, f)
        if timeslot not in self._frag:
            f["null_pdu"] = 1
            return
        off = parse_params(bits, off, CHANNEL_ALLOCATION, f)
        li = f.get("length_indication", 0)
        if li > 58:
            f["null_pdu"] = 1
            return
        end = min(start + li * 8, len(bits))
        real = end - off
        if f.get("fill_bit"):
            real = _strip_fill(bits, off, end)
        if real < 0:
            f["unknown_data"] = 1
            return
        buf, head = self._frag.pop(timeslot)
        full = np.concatenate([buf, bits[off:off + real]])
        for k in ("encryption_mode", "address_type", "ssi", "ussi", "smi", "event_label"):
            if k in head:
                f[k] = head[k]
        f["defragmented"] = len(full)
        self._llc(full, 0, f)

    def _frag_add_dmo(self, *a, **k):  # reserved for future DMO fragment support
        pass

    # ---- LLC / MLE / CMCE ---------------------------------------------------------------------
    def _llc(self, bits: np.ndarray, off: int, f: dict):
        ltype = bits_to_int(bits, off, 4)
        off += 4
        f["llc_pdu"] = LLC_PDU.get(ltype, str(ltype))
        if ltype in (0, 4):
            off += 2
        elif ltype in (1, 5):
            off += 1
        elif ltype == 3 or ltype == 7:
            off += 1
        elif ltype not in (2, 6):
            f["unknown_data"] = 1
            return
        if ltype >= 4 and not crc32_fcs_ok(bits[off:]):
            f["unknown_data"] = 1
            f["fcs"] = "bad"
            return
        end = len(bits) - 32 if ltype >= 4 else len(bits)
        self._mle(bits[:end], off, f)

    def _mle(self, bits: np.ndarray, off: int, f: dict):
        proto = bits_to_int(bits, off, 3)
        off += 3
        f["mle_protocol"] = MLE_PDU.get(proto, str(proto))
        if proto != 2:
            return
        ptype = bits_to_int(bits, off, 5)
        off += 5
        f["cmce"] = CMCE.get(ptype, f"CMCE-{ptype}")
        table = {2: D_CONNECT, 7: D_SETUP, 11: D_TX_GRANTED, 9: D_TX_CEASED, 6: D_RELEASE}.get(ptype)
        if table:
            parse_params(bits, off, table, f)
        elif ptype == 15:
            off = parse_params(bits, off, D_SDS_DATA, f)
            if "udata_length" in f:
                self._sds(bits[off:off + f["udata_length"]], f)
        elif ptype == 5:
            parse_params(bits, off, [R("call_id", 14)], f)

    @staticmethod
    def _sds(bits: np.ndarray, f: dict):
        if len(bits) < 8:
            return
        proto = bits_to_int(bits, 0, 8)
        f["sds_protocol"] = proto
        off = 8
        if proto > 127:  # SDS-TL: PDU type, then the transfer / report header
            msg_type = bits_to_int(bits, 8, 4)
            f["sds_tl_type"] = msg_type
            off = 12
            if msg_type == 0:      # SDS-TRANSFER: delivery report req(2) service sel(1) S/F ctl(1) msg ref(8)
                f["message_reference"] = bits_to_int(bits, off + 4, 8)
                if bits_to_int(bits, off + 3, 1):
                    return           # store-and-forward addressing not decoded
                off += 12
            elif msg_type == 1:    # SDS-REPORT: ack(1) rsv(2) S/F(1) status(8) msg ref(8)
                f["delivery_status"] = bits_to_int(bits, off + 4, 8)
                f["message_reference"] = bits_to_int(bits, off + 12, 8)
                return
            else:
                return
        if proto in (2, 9, 0x82, 0x89):
            off = parse_params(bits, off, SDS_SIMPLE_TEXT, f)
            scheme = f.get("text_coding_scheme", 0)
            body = bits[off:]
            if scheme == 0:  # 7-bit packed (GSM default alphabet, ASCII approximation)
                chars = [bits_to_int(body, i, 7) for i in range(0, len(body) - 6, 7)]
                f["sds_text"] = "".join(chr(c) if 32 <= c < 127 else "." for c in chars)
            else:
                data = bytes(bits_to_int(body, i, 8) for i in range(0, len(body) - 7, 8))
                try:
                    f["sds_text"] = data.decode(_TEXT_CODECS.get(scheme, "iso-8859-1"), errors="replace")
                except LookupError:
                    f["sds_text"] = data.decode("latin-1")

    # ---- DMO -----------------------------------------------------------------------------------
    def dmo_mac(self, bits: np.ndarray, timeslot: int) -> list[Pdu]:
        f: dict = {"timeslot": timeslot}
        ptype = bits_to_int(bits, 0, 2)
        f["mac_pdu"] = {0: "DMAC-DATA", 1: "DMAC-FRAG/END", 2: "reserved", 3: "DMAC-U-SIGNAL"}[ptype]
        if ptype == 0:
            parse_params(bits, 2, DMAC_DATA, f)
            if "message_type" in f:
                f["message"] = DMAC_MSG.get(f["message_type"], f"type {f['message_type']}")
        return [Pdu("mac", f)]
