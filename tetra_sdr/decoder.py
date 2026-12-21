"""Burst -> logical channels -> MAC/LLC/MLE/CMCE, plus network state tracking."""
from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field

import numpy as np

from . import coding as cd
from . import phy
from .mac import COMM_TYPE, MacParser, Pdu, band_frequency

SLOT_SAMPLES = phy.BURST_SAMPLES  # 255 symbols * 4 sps


@dataclass
class Event:
    kind: str           # sync | sysinfo | call | sds | mac | traffic | info
    text: str
    data: dict = field(default_factory=dict)
    t: float = field(default_factory=time.time)


@dataclass
class NetworkState:
    mode: str = "?"
    mcc: int | None = None
    mnc: int | None = None
    colour_code: int | None = None
    location_area: int | None = None
    dl_frequency: int | None = None
    encryption_on_cell: bool | None = None
    voice_service: bool | None = None
    bursts_ok: int = 0
    bursts_bad: int = 0
    traffic_slots: int = 0
    ber: float = 0.0
    freq_error_hz: float = 0.0
    calls: "OrderedDict[int, dict]" = field(default_factory=OrderedDict)
    ssis: dict = field(default_factory=dict)  # ssi -> count
    carriers: dict = field(default_factory=dict)  # dl frequency Hz -> {"role", "count", "slots", "first"}


class Decoder:
    def __init__(self, on_event=None):
        self.mac = MacParser()
        self.state = NetworkState()
        self.on_event = on_event or (lambda e: None)
        self.scr_init = cd.DEFAULT_SCRAMBLER_INIT
        self.synced = False
        self.mode = "TMO"
        self._sync_start = 0
        self._sync_slot = 0   # absolute slot counter at sync
        self._dmo_sync: dict = {}
        self.voice = None  # optional voice.VoiceSink
        self._band = self._offset = None  # from SYSINFO, used to turn carrier numbers into frequencies

    # ---- helpers ------------------------------------------------------------------------------
    def _emit(self, kind, text, **data):
        self.on_event(Event(kind, text, data))

    def _time(self, start: int):
        n = round((start - self._sync_start) / SLOT_SAMPLES)
        s = self._sync_slot + n
        return s % 4 + 1, (s // 4) % 18 + 1, (s // 72) % 60 + 1

    def _count(self, ok: bool, w: float = 1.0):
        if ok:
            self.state.bursts_ok += 1
        else:
            self.state.bursts_bad += 1

    # ---- entry point --------------------------------------------------------------------------
    def process(self, b: phy.Burst):
        self.state.freq_error_hz = 0.9 * self.state.freq_error_hz + 0.1 * b.freq_error_hz \
            if self.state.freq_error_hz else b.freq_error_hz
        if self.voice is not None:
            self.voice.tick(b.start / phy.FS_WORK)
        if b.kind == "STS":
            self._sync_burst(b)
        elif self.synced:
            self._normal_burst(b)

    # ---- sync burst ---------------------------------------------------------------------------
    def _sync_burst(self, b: phy.Burst):
        t1, ok, ber = cd.decode_punctured(phy.sb_bits(b.bits), cd.DEFAULT_SCRAMBLER_INIT, *cd.SCH_S[1:])
        self.state.ber = 0.5 * self.state.ber + 0.5 * ber
        self._count(ok)
        if not ok:
            return
        sync = self.mac.sync_pdu(t1)
        st = self.state
        if sync["mode"] == "TMO":
            self.mode = "TMO"
            self.scr_init = cd.scrambler_init_tmo(sync["mcc"], sync["mnc"], sync["colour_code"])
            tn = min(sync["timeslot"] + 1, 4)
            fn, mn = max(1, min(sync["frame"], 18)), max(1, min(sync["multiframe"], 60))
            self._sync_start = b.start
            self._sync_slot = ((mn - 1) * 18 + (fn - 1)) * 4 + (tn - 1)
            first = not self.synced
            self.synced = True
            st.mode, st.mcc, st.mnc, st.colour_code = "TMO", sync["mcc"], sync["mnc"], sync["colour_code"]
            if first or st.colour_code != sync["colour_code"]:
                self._emit("sync", f"TMO sync  MCC={sync['mcc']} MNC={sync['mnc']} CC={sync['colour_code']}  "
                                   f"TN={tn} FN={fn} MN={mn}  freq error {b.freq_error_hz:+.0f} Hz",
                           **sync)
            kind = cd.SCH_H
            t1b, ok2, ber2 = cd.decode_punctured(phy.sync_bkn2_tmo(b.bits), self.scr_init, *kind[1:])
            self._count(ok2)
            if ok2:
                self._handle(self.mac.tmo_mac(t1b, tn))
        else:
            self.mode = "DMO"
            st.mode = "DMO"
            self.synced = True
            self._dmo_sync = sync
            enc = sync.get("air_interface_encryption", 0)
            self._emit("sync", f"DMO sync  {COMM_TYPE.get(sync.get('communication_type'), '?')}  "
                               f"{'master' if sync.get('master_slave_link') else 'slave'}  "
                               f"TN={sync.get('timeslot', 0) + 1} FN={sync.get('frame', 0)}  "
                               f"encryption={'ON' if enc else 'off'}  freq error {b.freq_error_hz:+.0f} Hz", **sync)
            t1b, ok2, _ = cd.decode_punctured(phy.sync_bkn2_dmo(b.bits), cd.DEFAULT_SCRAMBLER_INIT, *cd.SCH_H[1:])
            self._count(ok2)
            if ok2:
                half = self.mac.dmo_sync_half(t1b, sync)
                if half:
                    self._dmo_half(half, sync)

    def _dmo_half(self, half: dict, sync: dict):
        if "mnc" in half and "src_address" in half:
            ctype = sync.get("communication_type", 0)
            if ctype == 0:
                self.scr_init = cd.scrambler_init_dmo(half["mnc"], half["src_address"])
            elif ctype == 1 and "repeater_address" in half:
                self.scr_init = cd.scrambler_init_dmo(half["repeater_address"], half["src_address"])
        msg = half.get("message_type")
        from .mac import DMAC_MSG
        self._emit("call", f"DMO {DMAC_MSG.get(msg, msg)}  from {half.get('src_address', '?')} "
                           f"to {half.get('dst_address', '?')}  MCC={half.get('mcc')} MNC={half.get('mnc')}",
                   **half)
        if "src_address" in half:
            self.state.ssis[half["src_address"]] = self.state.ssis.get(half["src_address"], 0) + 1

    # ---- normal bursts ------------------------------------------------------------------------
    def _normal_burst(self, b: phy.Burst):
        if self.mode == "DMO":
            self._normal_dmo(b)
            return
        tn, fn, _ = self._time(b.start)
        bits = b.bits
        aach = None
        bb, bb_ok = cd.rm3014_decode(cd.scramble(phy.ndb_bb_tmo(bits), self.scr_init))
        if bb_ok:
            aach = self.mac.aach(bb, fn)
        self._count(bb_ok)
        if not bb_ok:
            return  # almost certainly a false detection or a burst with the wrong scrambler
        traffic = aach["dl_channel"] == "traffic"
        if b.kind == "NTS1":
            if traffic:
                self.state.traffic_slots += 1
                if self.voice is not None:
                    t4 = cd.scramble(np.concatenate([phy.ndb_bkn1(bits), phy.ndb_bkn2_tmo(bits)]), self.scr_init)
                    self.voice.frame((tn, aach["field1"]), t4, b.start / phy.FS_WORK)
                else:
                    self._emit("traffic", f"TN{tn} traffic channel (voice/data, use --audio to listen)",
                               timeslot=tn, aach=aach)
                return
            t1, ok, ber = cd.decode_punctured(np.concatenate([phy.ndb_bkn1(bits), phy.ndb_bkn2_tmo(bits)]),
                                              self.scr_init, *cd.SCH_F[1:])
            self._count(ok)
            if ok:
                self._handle(self.mac.tmo_mac(t1, tn))
        else:
            t1, ok, ber = cd.decode_punctured(phy.ndb_bkn1(bits), self.scr_init, *cd.SCH_H[1:])
            self._count(ok)
            if ok:
                self._handle(self.mac.tmo_mac(t1, tn))
            if traffic:
                self.state.traffic_slots += 1
                self._emit("traffic", f"TN{tn} traffic channel (voice/data, not decoded)", timeslot=tn, aach=aach)
            else:
                t1, ok, ber = cd.decode_punctured(phy.ndb_bkn2_tmo(bits), self.scr_init, *cd.SCH_H[1:])
                self._count(ok)
                if ok:
                    self._handle(self.mac.tmo_mac(t1, tn))

    def _normal_dmo(self, b: phy.Burst):
        bits = b.bits
        if b.kind == "NTS1":
            t1, ok, _ = cd.decode_punctured(np.concatenate([phy.ndb_bkn1(bits), phy.ndb_bkn2_dmo(bits)]),
                                            self.scr_init, *cd.SCH_F[1:])
            if ok:
                self._handle(self.mac.dmo_mac(t1, 1))
            else:
                self.state.traffic_slots += 1
        else:
            for part in (phy.ndb_bkn1(bits), phy.ndb_bkn2_dmo(bits)):
                t1, ok, _ = cd.decode_punctured(part, self.scr_init, *cd.SCH_H[1:])
                if ok:
                    self._handle(self.mac.dmo_mac(t1, 1))
        self._count(True)

    # ---- PDU -> events ------------------------------------------------------------------------
    def _note_carrier(self, hz: int, role: str, slot=None):
        c = self.state.carriers.get(hz)
        if c is None:
            c = self.state.carriers[hz] = {"role": role, "count": 0, "slots": set(), "first": time.time()}
            self._emit("carrier", f"carrier {hz / 1e6:.4f} MHz seen ({role})", frequency=hz)
        if role == "main":
            c["role"] = "main"
        c["count"] += 1
        if slot:
            c["slots"].add(slot)

    def _note_allocation(self, f: dict):
        """A channel allocation names the carrier (and slots) a call was moved to."""
        if "carrier_number" not in f:
            return
        band = f.get("ext_frequency_band", self._band) if "ext_frequency_band" in f else self._band
        offset = f.get("ext_offset", self._offset) if "ext_frequency_band" in f else self._offset
        if band is None or offset is None:
            return  # SYSINFO not seen yet: cannot convert the carrier number
        hz = band_frequency(band, f["carrier_number"], offset)
        mask = f.get("timeslot_assigned", 0)
        slots = {tn for tn, bit in ((1, 8), (2, 4), (3, 2), (4, 1)) if mask & bit}
        for tn in slots or [None]:
            self._note_carrier(hz, "traffic", tn)

    def _handle(self, pdus: list[Pdu]):
        st = self.state
        for p in pdus:
            f = p.fields
            self._note_allocation(f)
            ssi = f.get("ssi") or f.get("ussi") or f.get("smi")
            if ssi:
                st.ssis[ssi] = st.ssis.get(ssi, 0) + 1
            if f.get("mac_pdu") == "MAC-BROADCAST" and f.get("broadcast_type") == 0:
                st.location_area = f.get("location_area")
                st.dl_frequency = f.get("dl_frequency")
                self._band, self._offset = f.get("frequency_band"), f.get("offset")
                self._note_carrier(f["dl_frequency"], "main")
                st.encryption_on_cell = bool(f.get("air_interface_encryption"))
                st.voice_service = bool(f.get("voice_service"))
                self._emit("sysinfo", f"SYSINFO  DL {f['dl_frequency'] / 1e6:.4f} MHz  LA={f['location_area']}  "
                                      f"encryption={'ON' if f.get('air_interface_encryption') else 'off'}  "
                                      f"voice={'yes' if f.get('voice_service') else 'no'}  "
                                      f"registration={'required' if f.get('registration_required') else 'open'}",
                           **f)
            elif f.get("encrypted"):
                self._emit("mac", f"{f['mac_pdu']} to {ssi}  ENCRYPTED (air-interface), cannot be decoded", **f)
            elif "cmce" in f:
                self._cmce(f, ssi)
            elif f.get("mac_pdu") == "DMAC-DATA":
                self._emit("mac", f"DMO {f.get('message', '')}  {f.get('src_address', '')} -> {f.get('dst_address', '')}",
                           **f)
            # Remaining PDUs carry nothing we can show (broadcast address 0xFFFFFF, empty or
            # unparsed MM/other-protocol payloads); they are counted in the summary but not printed.

    def _cmce(self, f: dict, ssi):
        st = self.state
        name = f["cmce"]
        cid = f.get("call_id")
        if name == "D-SDS-DATA":
            who = f.get("calling_party_ssi")
            text = f.get("sds_text")
            self._emit("sds", f"SDS  {who} -> {ssi}" + (f"  \"{text}\"" if text else
                                                         f"  (protocol {f.get('sds_protocol', '?')}, not text)"),
                       **f)
            return
        extra = ""
        if name == "D-SETUP":
            extra = (f"  group/dest={ssi}  from={f.get('calling_party_ssi', '?')}  "
                     f"{COMM_TYPE.get(f.get('communication_type'), '')}  "
                     f"{'duplex' if f.get('simplex_duplex') else 'simplex'}  "
                     f"{'ENCRYPTED' if f.get('encryption_flag') else 'clear'}")
            st.calls[cid] = {"group": ssi, "from": f.get("calling_party_ssi"), "t": time.time(),
                             "encrypted": bool(f.get("encryption_flag"))}
            while len(st.calls) > 50:
                st.calls.popitem(last=False)
        elif name == "D-TX-GRANTED":
            extra = f"  talker={f.get('transmitting_party_ssi', '?')}"
            if cid in st.calls and "transmitting_party_ssi" in f:
                st.calls[cid]["from"] = f["transmitting_party_ssi"]
        elif name == "D-RELEASE":
            extra = f"  cause={f.get('disconnect_cause')}"
            st.calls.pop(cid, None)
        self._emit("call", f"{name}  call={cid}{extra}", **f)
