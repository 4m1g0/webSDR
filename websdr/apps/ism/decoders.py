"""Protocol decoders for 433 MHz sensors.

A `Decoder` slices a pulse train into bit rows (`slice`), decodes every row (`decode_row`) and reports a reading when at
least `min_repeats` identical valid rows are seen (sensors repeat their frame).  `decode_train` returns a dict
``{"model","id","channel","fields":{...},"mic","repeats","raw"}`` or None.  Unknown signals are never discarded by this module.

Source cross-check (public rtl_433 source, github.com/merbanan/rtl_433, src/devices/*.c and src/pulse_slicer.c, read while
writing this file; timings, bit layouts and checksums below were compared line by line):
  CROSS-CHECKED : Nexus (nexus.c), Prologue (prologue.c), Acurite 609TXC (acurite.c), LaCrosse TX (lacrosse.c),
                  Fine Offset WH2/WH5 (fineoffset.c), Fine Offset WH25 (fineoffset.c, FSK), Oregon Scientific v2.1
                  THGR122N/THGR228N/THGR968 (oregon_scientific.c), Hideki TS04 / temperature (hideki.c),
                  generic EV1527/PT2262 remotes (generic_remote.c).
  NOT CROSS-CHECKED against real captures: no hardware was available, every decoder is only validated against the
  encoders in synth.py, which were written from the same source.  Documented deviations: EV1527 requires 2 identical
  frames (rtl_433 accepts 1), WH25 ignores the nominal frame length dispatch (WH24/WH65 are not implemented), Oregon v2.1
  handles only the THGR122N/228N/968 family.
"""
from __future__ import annotations

import json

from .dsp import Burst
from .pulses import (PulseTrain, bits_to_bytes, crc8, find_repeated_row, int_bits, parity8, reflect4, reflect8,
                     row_hex, search_bits, slice_dmc, slice_manchester_zerobit, slice_pcm, slice_ppm, slice_pwm, xor_bytes)


def _s16(v: int, bits: int) -> int:
    v &= (1 << bits) - 1
    return v - (1 << bits) if v & (1 << (bits - 1)) else v


class Decoder:
    name = ""
    models: tuple = ()
    source = ""
    train = "ook"                 # "ook" or "fsk": which pulse train is fed
    min_repeats = 1

    def slice(self, tr: PulseTrain) -> list[list[int]]:
        raise NotImplementedError

    def decode_row(self, bits: list[int], rows: list[list[int]]) -> dict | None:
        raise NotImplementedError

    def decode_train(self, tr: PulseTrain) -> dict | None:
        rows = self.slice(tr)
        found: dict[tuple, list] = {}
        for r in rows:
            try:
                res = self.decode_row(r, rows)
            except (IndexError, ValueError):
                res = None
            if res is not None:
                key = tuple(r)
                ent = found.setdefault(key, [res, 0])
                ent[1] += 1
        if not found:
            return None
        # group identical decoded readings (different rows can carry the same reading)
        groups: dict[str, list] = {}
        for key, (res, cnt) in found.items():
            k = json.dumps(res, sort_keys=True, default=str)
            g = groups.setdefault(k, [res, 0, key])
            g[1] += cnt
        res, cnt, key = max(groups.values(), key=lambda g: g[1])
        if cnt < self.min_repeats:
            return None
        res = dict(res)
        res["repeats"] = cnt
        res["raw"] = row_hex(list(key))
        res.setdefault("mic", "")
        return res


# ------------------------------------------------------------------------------------------------ PPM family

class Nexus(Decoder):
    name = "Nexus"
    models = ("Nexus-T", "Nexus-TH")
    source = "rtl_433 nexus.c (cross-checked). PPM, pulse 500 us, gap 1000/2000 us, sync gap 4000 us, 36 bits x12"
    min_repeats = 3

    def slice(self, tr):
        return slice_ppm(tr, 1000, 2000, gap_limit=3000, reset=5000)

    def decode_row(self, bits, rows):
        if len(bits) < 36 or len(bits) > 37:
            return None
        b = bits_to_bytes(bits[:36], 0, 40)
        if (b[3] & 0xF0) != 0xF0:
            return None
        if (b[0] == 0 and b[2] == 0 and b[3] == 0) or (b[0] == 0xFF and b[2] == 0xFF and b[3] == 0xFF):
            return None
        if (b[1] & 0x30) == 0x30:
            return None
        crc_in = [b[0], b[1], b[2], b[3] & 0xF0, ((b[3] & 0x0F) << 4) | ((b[4] & 0xF0) >> 4)]
        if crc8(crc_in, 0x31, 0x6C) == 0:           # looks like a Rubicson / Solight TE44 frame: rejected like rtl_433 does
            return None
        temp_raw = _s16((b[1] << 8 | b[2]) & 0xFFF, 12)
        hum = ((b[3] & 0x0F) << 4) | (b[4] >> 4)
        if hum != 0 and hum > 100:
            return None
        f = {"battery_ok": bool(b[1] & 0x80), "temperature_C": round(temp_raw * 0.1, 1)}
        if hum:
            f["humidity"] = hum
        if b[1] & 0x40:
            f["test"] = True
        return {"model": "Nexus-TH" if hum else "Nexus-T", "id": b[0], "channel": ((b[1] & 0x30) >> 4) + 1, "fields": f}


class Prologue(Decoder):
    name = "Prologue"
    models = ("Prologue-TH",)
    source = "rtl_433 prologue.c (cross-checked). PPM, pulse 500 us, gap 2000/4000 us, sync gap 9000 us, 36 bits x7"
    min_repeats = 4

    def slice(self, tr):
        return slice_ppm(tr, 2000, 4000, gap_limit=7000, reset=10000)

    def decode_row(self, bits, rows):
        if len(bits) < 36 or len(bits) > 37:
            return None
        if 0 < len(rows[0]) <= 8:
            return None                               # Alecto/Auriol v2 has 8 sync bits
        b = bits_to_bytes(bits[:36], 0, 40)
        if (b[0] & 0xF0) not in (0x90, 0x50):
            return None
        temp_raw = _s16(((b[2] << 8) | (b[3] & 0xF0)) >> 4, 12)
        hum = ((b[3] & 0x0F) << 4) | (b[4] >> 4)
        f = {"battery_ok": bool(b[1] & 0x08), "temperature_C": round(temp_raw * 0.1, 1), "button": (b[1] & 0x04) >> 2}
        if hum != 0xCC:
            f["humidity"] = hum
        return {"model": "Prologue-TH", "id": ((b[0] & 0x0F) << 4) | ((b[1] & 0xF0) >> 4), "channel": (b[1] & 0x03) + 1,
                "fields": f}


class Acurite609(Decoder):
    name = "Acurite 609TXC"
    models = ("Acurite-609TXC",)
    source = "rtl_433 acurite.c acurite_th_decode (cross-checked). PPM, pulse ~500 us, gap 1000/2000 us, 40 bits, byte sum checksum"

    def slice(self, tr):
        return slice_ppm(tr, 1000, 2000, gap_limit=3000, reset=10000)

    def decode_row(self, bits, rows):
        if len(bits) != 40:
            return None
        b = bits_to_bytes(bits)
        ck = b[0] + b[1] + b[2] + b[3]
        if ck == 0 or (ck & 0xFF) != b[4]:
            return None
        temp_raw = _s16(((b[1] & 0x0F) << 8) | b[2], 12)
        hum = b[3]
        if hum > 100:
            return None
        status = (b[1] & 0xF0) >> 4
        return {"model": "Acurite-609TXC", "id": b[0], "channel": None, "mic": "CHECKSUM",
                "fields": {"battery_ok": not (status & 0x8), "temperature_C": round(temp_raw * 0.1, 1), "humidity": hum,
                           "status": status}}


# ------------------------------------------------------------------------------------------------ PWM family

class LaCrosseTX(Decoder):
    name = "LaCrosse TX"
    models = ("LaCrosse-TX",)
    source = "rtl_433 lacrosse.c (cross-checked). PWM, short pulse 550 us = 1, long 1400 us = 0, gap 1000 us, 44 bits, parity + nibble sum"

    def slice(self, tr):
        return slice_pwm(tr, 550, 1400, gap_limit=3000, reset=8000)

    def decode_row(self, bits, rows):
        if len(bits) != 44:
            return None
        n = [sum(bits[4 * i + k] << (3 - k) for k in range(4)) for i in range(11)]
        if n[0] != 0 or n[1] != 0xA:
            return None
        parity = sum(bin(n[i]).count("1") for i in (5, 6, 7)) + (n[4] & 1)
        if (sum(n[:10]) & 0xF) != n[10] or parity % 2:
            return None
        mtype = n[2]
        sid = (n[3] << 3) + (n[4] >> 1)
        raw = (n[5] << 8) | (n[6] << 4) | n[7]
        val = n[5] * 10 + n[6] + n[7] * 0.1
        if n[5] != n[8] or n[6] != n[9]:
            return None
        if mtype == 0x00:
            return {"model": "LaCrosse-TX", "id": sid, "channel": None, "mic": "PARITY",
                    "fields": {"temperature_C": round(val - 50.0, 1)}}
        if mtype == 0x0E and raw != 0xFF:
            return {"model": "LaCrosse-TX", "id": sid, "channel": None, "mic": "PARITY", "fields": {"humidity": round(val, 1)}}
        return None


class FineOffsetWH2(Decoder):
    name = "Fine Offset WH2/WH5"
    models = ("Fineoffset-WH2", "Fineoffset-WH5")
    source = "rtl_433 fineoffset.c fineoffset_WH2_decode (cross-checked). PWM, short 544 us = 1, long 1524 us = 0, gap 1036 us, 48/47 bits, CRC-8 poly 0x31"

    def slice(self, tr):
        return slice_pwm(tr, 500, 1500, gap_limit=0, reset=1200, tol=160)

    def decode_row(self, bits, rows):
        n = len(bits)
        if n == 48 and bits[:8] == [1] * 8:
            b = bits_to_bytes(bits, 8, 40)
            model = "Fineoffset-WH2"
        elif n == 47 and bits[:8] == [1, 1, 1, 1, 1, 1, 1, 0]:
            b = bits_to_bytes(bits, 7, 40)
            model = "Fineoffset-WH5"
        else:
            return None
        if b[4] != crc8(b[:4], 0x31, 0):
            return None
        if (b[0] >> 4) != 4:
            return None
        sid = ((b[0] & 0x0F) << 4) | ((b[1] & 0xF0) >> 4)
        t = ((b[1] & 0x0F) << 8) | b[2]
        if model == "Fineoffset-WH5":
            temp = (t - 400) * 0.1
            if not -40.0 <= temp <= 60.0:
                return None
        else:
            temp = (-(t & 0x7FF) if t & 0x800 else t) * 0.1
        f = {"temperature_C": round(temp, 1)}
        if b[3] != 0xFF:
            f["humidity"] = b[3]
        return {"model": model, "id": sid, "channel": None, "mic": "CRC", "fields": f}


class Ev1527(Decoder):
    name = "EV1527 / PT2262"
    models = ("Generic-Remote",)
    source = ("rtl_433 generic_remote.c (cross-checked). PWM, short ~464 us, long ~1404 us, 24 bits + sync pulse (25 pulses per row). "
              "Deviation: 2 identical frames are required. Remotes are only displayed, nothing is ever transmitted")
    min_repeats = 2

    def slice(self, tr):
        return slice_pwm(tr, 464, 1404, gap_limit=0, reset=1800, tol=200)

    def decode_row(self, bits, rows):
        if len(bits) != 25 or bits[24] != 1:
            return None
        code = [1 - x for x in bits[:24]]               # long pulse = 1
        v = 0
        for x in code:
            v = (v << 1) | x
        if v >> 8 == 0 or (v & 0xFF) == 0:
            return None
        tri = "".join({0: "0", 1: "Z", 2: "X", 3: "1"}[(v >> i) & 3] for i in range(22, -1, -2))
        return {"model": "Generic-Remote", "id": f"{v >> 4:05X}", "channel": None, "mic": "",
                "fields": {"code": f"{v:06X}", "address": f"{v >> 4:05X}", "data": f"{v & 0xF:04b}", "tristate": tri}}


# ------------------------------------------------------------------------------------------------ Manchester family

def _oregon_checksum_ok(msg: list[int], idx: int) -> bool:
    """rtl_433 validate_os_checksum for an odd checksum nibble index (15 for the THGR family)."""
    s = 0
    for i in range(0, idx - 1, 2):
        s += (msg[i >> 1] >> 4) + (msg[i >> 1] & 0x0F)
    s += msg[idx >> 1] >> 4
    ck = (msg[idx >> 1] & 0x0F) | (msg[(idx + 1) >> 1] & 0xF0)
    return (s & 0xFF) == ck


class OregonV21(Decoder):
    name = "Oregon Scientific v2.1"
    models = ("Oregon-THGR122N", "Oregon-THGR228N", "Oregon-THGR968")
    source = ("rtl_433 oregon_scientific.c oregon_scientific_v2_1_decode + pulse_slicer_manchester_zerobit (cross-checked). "
              "Half-bit ~488 us; raw bits 0x55.. preamble, sync 0x5599/0xAA99, then (inverted, bit) pairs; nibbles LSB first; THGR122N/228N/968 only")

    def slice(self, tr):
        return slice_manchester_zerobit(tr, 440, 2400)

    def decode_row(self, row, rows):
        b = bits_to_bytes(row)
        if len(b) < 7:
            return None
        if not ((b[1] == 0x55 and b[2] == 0x55) or (b[1] == 0xAA and b[2] == 0xAA)):
            return None
        sync_val = (b[3] << 24) | (b[4] << 16) | (b[5] << 8) | b[6]
        pat_idx = -1
        for pi in range(8):
            mask = (0xFFFF0000 >> pi) & 0xFFFFFFFF
            if (sync_val & mask) in ((0x55990000 >> pi) & 0xFFFFFFFF, (0xAA990000 >> pi) & 0xFFFFFFFF):
                pat_idx = pi
                break
        if pat_idx < 0:
            return None
        pos = pat_idx + 40
        data: list[int] = []
        while pos + 1 < len(row) and len(data) < 173:
            b1, b2 = row[pos], row[pos + 1]
            pos += 2
            if b1 == b2:
                break
            data.append(b2)
        mb = bits_to_bytes(data)
        msg = [(reflect4(x >> 4) << 4) | reflect4(x & 0xF) for x in mb]
        nbits = len(data)
        if len(msg) < 9:
            return None
        sid = (msg[0] << 8) | msg[1]
        if sid not in (0x1D20, 0x1D30):
            return None
        if not ((nbits == 68 or nbits == 76) and _oregon_checksum_ok(msg, 15)):
            return None
        chan = (msg[2] >> 4) & 0x0F
        dev = (msg[2] & 0x0F) | (msg[3] & 0xF0)
        batt_low = (msg[3] >> 2) & 1
        temp = (((msg[5] >> 4) * 100) + ((msg[4] & 0x0F) * 10) + ((msg[4] >> 4) & 0x0F)) / 10.0
        temp += (msg[5] & 0x07) * 100.0
        if msg[5] & 0x08:
            temp = -temp
        hum = (msg[6] & 0x0F) * 10 + (msg[6] >> 4)
        if sid == 0x1D30:
            model = "Oregon-THGR968"
        else:
            model = "Oregon-THGR228N" if nbits == 68 else "Oregon-THGR122N"
        return {"model": model, "id": dev, "channel": chan, "mic": "CHECKSUM",
                "fields": {"battery_ok": not batt_low, "temperature_C": round(temp, 1), "humidity": hum}}


class HidekiTS04(Decoder):
    name = "Hideki TS04"
    models = ("Hideki-TS04", "Hideki-Temperature")
    source = ("rtl_433 hideki.c hideki_ts04_decode + pulse_slicer_dmc (cross-checked). DMC, half-bit 520 us, 9 bits per byte "
              "(8 + even parity), bits inverted, XOR byte + CRC-8 poly 0x07, bytes reflected. Wind and rain variants not implemented")

    def slice(self, tr):
        return slice_dmc(tr, 520, 1040, 4000, 240)

    def decode_row(self, row, rows):
        ulen = (len(row) + 4) // 9
        if ulen not in (10, 8):
            return None
        stype = "ts04" if ulen == 10 else "temp"
        ulen -= 1
        sync = 0
        for k in range(9):
            sync = (sync << 1) | (row[k] if k < len(row) else 0)
        startpos = -1
        for i in range(4):
            if sync == 0x0D:
                startpos = 9 - i
                break
            sync >>= 1
        if startpos < 0:
            return None
        inv = [1 - x for x in row]
        pkt = []
        for i in range(ulen):
            off = startpos + i * 9
            if off + 9 > len(inv):
                return None
            v = 0
            for k in range(8):
                v = (v << 1) | inv[off + k]
            if inv[off + 8] != parity8(v):
                return None
            pkt.append(v)
        if xor_bytes(pkt[:ulen - 1]) != 0:
            return None
        if crc8(pkt, 0x07, 0) != 0:
            return None
        pkt = [reflect8(x) for x in pkt]
        if ((pkt[1] >> 1) & 0x1F) + 2 != ulen:
            return None
        chan = (pkt[0] >> 5) & 0x0F
        if chan >= 5:
            chan -= 1
        rc = pkt[0] & 0x0F
        temp = (pkt[4] & 0x0F) * 100 + ((pkt[3] & 0xF0) >> 4) * 10 + (pkt[3] & 0x0F)
        if ((pkt[4] >> 7) & 1) == 0:
            temp = -temp
        f = {"battery_ok": bool((pkt[4] >> 6) & 1), "temperature_C": round(temp / 10.0, 1)}
        model = "Hideki-Temperature"
        if stype == "ts04":
            f["humidity"] = ((pkt[5] & 0xF0) >> 4) * 10 + (pkt[5] & 0x0F)
            model = "Hideki-TS04"
        return {"model": model, "id": rc, "channel": chan, "mic": "CRC", "fields": f}


# ------------------------------------------------------------------------------------------------ FSK

class FineOffsetWH25(Decoder):
    name = "Fine Offset WH25"
    models = ("Fineoffset-WH25",)
    train = "fsk"
    source = ("rtl_433 fineoffset.c fineoffset_WH25_callback (cross-checked). FSK PCM/NRZ, 58 us per bit, preamble aa 2d d4, "
              "8 payload bytes with byte-sum and nibble-swapped XOR checks. Deviation: no frame-length dispatch")

    def slice(self, tr):
        return slice_pcm(tr, 58.0)

    def decode_row(self, row, rows):
        pat = [1, 0, 1, 0, 1, 0, 1, 0] + [0, 0, 1, 0, 1, 1, 0, 1] + [1, 1, 0, 1, 0, 1, 0, 0]
        i = search_bits(row, pat)
        if i < 0 or i + 24 + 64 > len(row):
            return None
        b = bits_to_bytes(row, i + 24, 64)
        if (b[0] & 0xF0) != 0xE0:
            return None
        if (sum(b[:6]) & 0xFF) != b[6]:
            return None
        x = xor_bytes(b[:6])
        if (((x & 0x0F) << 4) | (x >> 4)) != b[7]:
            return None
        sid = ((b[0] & 0x0F) << 4) | (b[1] >> 4)
        temp_raw = ((b[1] & 0x03) << 8) | b[2]
        press = (b[4] << 8) | b[5]
        f = {"battery_ok": not ((b[1] & 0x08) >> 3), "temperature_C": round((temp_raw - 400) * 0.1, 1), "humidity": b[3]}
        if press != 0xFFFF:
            f["pressure_hPa"] = round(press * 0.1, 1)
        return {"model": "Fineoffset-WH25", "id": sid, "channel": None, "mic": "CRC", "fields": f}


DECODERS: list[Decoder] = [Nexus(), Prologue(), Acurite609(), LaCrosseTX(), FineOffsetWH2(), Ev1527(), OregonV21(),
                           HidekiTS04(), FineOffsetWH25()]


def decode_train(tr: PulseTrain | None, kind: str, decoders=None) -> dict | None:
    if tr is None:
        return None
    for d in (decoders or DECODERS):
        if d.train != kind:
            continue
        try:
            r = d.decode_train(tr)
        except Exception:                                # a decoder must never break the pipeline
            r = None
        if r:
            r["decoder"] = d.name
            r["mod"] = kind
            return r
    return None


def decode_burst(burst: Burst, decoders=None) -> dict | None:
    """First decoder that validates the burst (checksum/CRC protected)."""
    r = decode_train(burst.ook, "ook", decoders)
    if r is None:
        r = decode_train(burst.fsk, "fsk", decoders)
    return r


def try_all(burst: Burst) -> list[dict]:
    """Every decoder on every train and on the polarity-inverted trains (the 'Intentar decodificar' button)."""
    out = []
    for label, tr in (("ook", burst.ook), ("ook-inv", burst.ook.inverted() if burst.ook else None),
                      ("fsk", burst.fsk), ("fsk-inv", burst.fsk.inverted() if burst.fsk else None)):
        if tr is None:
            continue
        kind = "ook" if label.startswith("ook") else "fsk"
        for d in DECODERS:
            if d.train != kind:
                continue
            try:
                r = d.decode_train(tr)
            except Exception:
                r = None
            if r:
                r["decoder"], r["mod"], r["train"] = d.name, kind, label
                out.append(r)
    return out
