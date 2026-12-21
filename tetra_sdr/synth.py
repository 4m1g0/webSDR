"""Synthetic TETRA downlink generator, used for the self-test (no radio or real signal needed).

It builds a small but valid TMO downlink (sync bursts with BSCH + SYSINFO, AACH, D-SETUP, D-SDS-DATA text),
modulates it as pi/4-DQPSK with RRC shaping, and returns IQ at 1.8 MS/s with a carrier offset and noise.
"""
from __future__ import annotations

import numpy as np
from scipy import signal

from . import coding as cd
from . import phy


def b(value: int, n: int) -> np.ndarray:
    return np.array([(value >> (n - 1 - i)) & 1 for i in range(n)], dtype=np.uint8)


def cat(*parts) -> np.ndarray:
    return np.concatenate([np.asarray(p, dtype=np.uint8) for p in parts])


def pad(bits: np.ndarray, n: int) -> np.ndarray:
    return cat(bits, np.zeros(n - len(bits), dtype=np.uint8))


def sync_pdu(cc, tn, fn, mn, mcc, mnc) -> np.ndarray:
    return cat(b(0, 4), b(cc, 6), b(tn, 2), b(fn, 5), b(mn, 6), b(0, 2), b(0, 3), b(0, 1), b(0, 1), b(0, 1),
               b(mcc, 10), b(mnc, 14), b(0, 2), b(0, 2), b(0, 1))


def sysinfo_pdu(carrier, band, offset, la, enc=0) -> np.ndarray:
    return pad(cat(b(2, 2), b(0, 2), b(carrier, 12), b(band, 4), b(offset, 2), b(0, 3), b(0, 1), b(0, 2),
                   b(0, 3), b(0, 4), b(0, 4), b(0, 4), b(0, 1), b(0, 16), b(0, 2), b(0, 20), b(la, 14),
                   b(0xFFFF, 16), b(0, 1), b(0, 1), b(0, 1), b(0, 1), b(0, 1), b(1, 1), b(1, 1), b(0, 1),
                   b(0, 1), b(0, 1), b(enc, 1), b(0, 1)), 124)


def alloc_bits(carrier: int, tn_mask: int = 4) -> np.ndarray:
    """Channel allocation element (flag=1) pointing a call at `carrier` (band/offset as in SYSINFO)."""
    return cat(b(1, 1), b(0, 2), b(tn_mask, 4), b(3, 2), b(0, 1), b(0, 1), b(carrier, 12), b(0, 1), b(1, 2))


def mac_resource(ssi: int, payload: np.ndarray, total: int, alloc: np.ndarray | None = None) -> np.ndarray:
    """MAC-RESOURCE (no encryption) carrying `payload` (LLC onwards), padded with fill bits."""
    chan = alloc if alloc is not None else b(0, 1)
    head_len = 2 + 1 + 1 + 2 + 1 + 6 + 3 + 24 + 1 + 1 + len(chan)  # up to the end of the allocation element
    n = head_len + len(payload)
    octets = -(-n // 8)
    fill = 1 if octets * 8 > n else 0
    body = cat(b(0, 2), b(fill, 1), b(0, 1), b(0, 2), b(0, 1), b(octets, 6), b(1, 3), b(ssi, 24), b(0, 1),
               b(0, 1), chan, payload)
    if fill:
        body = cat(body, [1], np.zeros(octets * 8 - n - 1, dtype=np.uint8))
    return pad(body, total)


def d_setup(ssi, calling, call_id, enc=0) -> np.ndarray:
    llc = cat(b(2, 4))                                   # BL-UDATA (no FCS)
    mle = cat(b(2, 3), b(7, 5))                          # CMCE, D-SETUP
    setup = cat(b(call_id, 14), b(5, 4), b(0, 1), b(0, 1), b(0, 3), b(enc, 1), b(1, 2),
                b(0, 2), b(0, 2), b(0, 1), b(0, 4), b(1, 1), b(0, 1), b(0, 1), b(1, 1), b(1, 2),
                b(calling, 24), b(0, 1))
    return cat(llc, mle, setup)


def d_sds_text(calling: int, text: str) -> np.ndarray:
    chars = np.concatenate([b(ord(c), 8) for c in text])
    sds = cat(b(0x02, 8), b(0, 1), b(1, 7), chars)       # simple text messaging, ISO 8859-1
    return cat(b(2, 4), b(2, 3), b(15, 5), b(1, 2), b(calling, 24), b(3, 2), b(len(sds), 11), sds)


def aach_bits(header=0, f1=0, f2=0) -> np.ndarray:
    return cd.rm3014_encode(cat(b(header, 2), b(f1, 6), b(f2, 6)))


class Modulator:
    def __init__(self):
        self.phase = 0.0

    def symbols(self, bits: np.ndarray) -> np.ndarray:
        ang = phy.dibits_to_angles(bits)
        ph = self.phase + np.cumsum(ang)
        self.phase = float(ph[-1])
        return np.exp(1j * ph)


def build_burst(kind: str, scr: int, *, sb=None, bkn=None, aach=None, sch_f=None, bkn2=None,
                traffic=None) -> np.ndarray:
    """Return the 510 transmitted bits of one downlink burst."""
    out = np.zeros(510, dtype=np.uint8)
    if kind == "SB":
        out[14:94] = np.concatenate([np.tile([1, 1], 4), np.tile([0, 0], 32), np.tile([1, 1], 4)])
        out[94:214] = cd.encode_punctured(sb, cd.DEFAULT_SCRAMBLER_INIT, cd.SCH_S[1], 120)
        out[214:252] = phy._bits(phy.STS)
        out[252:282] = cd.scramble(aach, scr)
        out[282:498] = cd.encode_punctured(bkn2, scr, cd.SCH_H[1], 216)
    elif kind == "NDB1":
        full = cd.scramble(traffic, scr) if traffic is not None else \
            cd.encode_punctured(sch_f, scr, cd.SCH_F[1], 432)
        out[14:230] = full[:216]
        out[282:498] = full[216:]
        bb = cd.scramble(aach, scr)
        out[230:244], out[266:282] = bb[:14], bb[14:]
        out[244:266] = phy._bits(phy.NTS1)
    else:  # NDB2
        out[14:230] = cd.encode_punctured(bkn, scr, cd.SCH_H[1], 216)
        out[282:498] = cd.encode_punctured(bkn2, scr, cd.SCH_H[1], 216)
        bb = cd.scramble(aach, scr)
        out[230:244], out[266:282] = bb[:14], bb[14:]
        out[244:266] = phy._bits(phy.NTS2)
    return out


def make_downlink(seconds=4.0, mcc=214, mnc=9, cc=17, snr_db=18.0, cfo_hz=1500.0, offset_hz=250_000.0,
                  fs=1_800_000, seed=7, timing_shift=37) -> np.ndarray:
    rng = np.random.default_rng(seed)
    scr = cd.scrambler_init_tmo(mcc, mnc, cc)
    slots = int(seconds * 18000 / 255) + 2
    mod = Modulator()
    syms = [mod.symbols(rng.integers(0, 2, 20).astype(np.uint8))]  # lead-in
    for s in range(slots):
        tn, fn, mn = s % 4 + 1, (s // 4) % 18 + 1, (s // 72) % 60 + 1
        sdu = pad(cat(b(0, 2), b(0, 122)), 124)
        if fn == 18 and tn == 1:
            sb = sync_pdu(cc, tn - 1, fn, mn, mcc, mnc)
            burst = build_burst("SB", scr, sb=sb, aach=aach_bits(0, 0, 0),
                                bkn2=sysinfo_pdu(carrier=1000 + 20, band=3, offset=0, la=4242))
        elif fn % 6 == 2 and tn == 1:
            burst = build_burst("NDB1", scr, aach=aach_bits(0, 0, 0),
                                sch_f=mac_resource(0x123456, d_setup(0x123456, 0x00BEEF, 77), 268,
                                                   alloc=alloc_bits(1040)))
        elif fn % 6 == 4 and tn == 1:
            burst = build_burst("NDB1", scr, aach=aach_bits(0, 0, 0),
                                sch_f=mac_resource(0x654321, d_sds_text(0x00BEEF, "HELLO WALKIE"), 268))
        else:
            burst = build_burst("NDB2", scr, aach=aach_bits(0, 0, 0), bkn=sdu, bkn2=sdu)
        syms.append(mod.symbols(burst))
    sym = np.concatenate(syms)
    up = np.zeros(len(sym) * phy.SPS, dtype=complex)
    up[:: phy.SPS] = sym
    tx = signal.lfilter(phy.rrc_taps(), 1.0, up)
    wide = signal.resample_poly(tx, fs // phy.FS_WORK, 1)
    wide = np.concatenate([np.zeros(timing_shift), wide])
    n = np.arange(len(wide))
    wide = wide * np.exp(2j * np.pi * (offset_hz + cfo_hz) * n / fs)
    p = np.mean(np.abs(wide[len(wide) // 4:]) ** 2)
    sigma = np.sqrt(p / 10 ** (snr_db / 10) / 2)
    wide = wide + sigma * (rng.standard_normal(len(wide)) + 1j * rng.standard_normal(len(wide)))
    return wide.astype(np.complex64)


def to_cu8(iq: np.ndarray) -> np.ndarray:
    peak = np.percentile(np.abs(iq), 99.9)
    x = iq / peak * 0.8
    out = np.empty(len(iq) * 2, dtype=np.uint8)
    out[0::2] = np.clip(x.real * 127 + 127.5, 0, 255)
    out[1::2] = np.clip(x.imag * 127 + 127.5, 0, 255)
    return out


def make_dmo_sync(bursts=6, mcc=214, mnc=9, src=0x00ABCD, dst=0x000123, snr_db=-6.0, cfo_hz=-900.0,
                  offset_hz=250_000.0, fs=1_800_000, seed=11) -> np.ndarray:
    """A direct-mode (DMO) transmission: a few DM-SETUP synchronisation bursts separated by silence."""
    rng = np.random.default_rng(seed)
    mod = Modulator()
    syms = [mod.symbols(rng.integers(0, 2, 40).astype(np.uint8))]
    sch_s = pad(cat(b(12, 4), b(0, 2), b(0, 2), b(1, 1), b(0, 1), b(0, 2), b(0, 2), b(5, 5), b(0, 2),
                    b(0, 39)), 60)
    sch_h = pad(cat(b(0, 10), b(1, 1), b(0, 1), b(0, 2), b(1, 2), b(dst, 24), b(1, 2), b(src, 24),
                    b(mcc, 10), b(mnc, 14), b(1, 5)), 124)
    for _ in range(bursts):
        burst = np.zeros(510, dtype=np.uint8)
        burst[14:94] = np.concatenate([np.tile([1, 1], 4), np.tile([0, 0], 32), np.tile([1, 1], 4)])
        burst[94:214] = cd.encode_punctured(sch_s, cd.DEFAULT_SCRAMBLER_INIT, cd.SCH_S[1], 120)
        burst[214:252] = phy._bits(phy.STS)
        burst[252:468] = cd.encode_punctured(sch_h, cd.DEFAULT_SCRAMBLER_INIT, cd.SCH_H[1], 216)
        syms.append(mod.symbols(burst))
        syms.append(mod.symbols(rng.integers(0, 2, 2 * 600).astype(np.uint8)) * 0.0)  # carrier off between bursts
    sym = np.concatenate(syms)
    up = np.zeros(len(sym) * phy.SPS, dtype=complex)
    up[:: phy.SPS] = sym
    tx = signal.lfilter(phy.rrc_taps(), 1.0, up)
    wide = signal.resample_poly(tx, fs // phy.FS_WORK, 1)
    n = np.arange(len(wide))
    wide = wide * np.exp(2j * np.pi * (offset_hz + cfo_hz) * n / fs)
    p = np.mean(np.abs(wide[np.abs(wide) > 0.1]) ** 2)
    sigma = np.sqrt(p / 10 ** (snr_db / 10) / 2)
    wide = wide + sigma * (rng.standard_normal(len(wide)) + 1j * rng.standard_normal(len(wide)))
    return wide.astype(np.complex64)


def make_voice_call(frames, mcc=214, mnc=9, cc=17, snr_db=-4.0, cfo_hz=800.0, offset_hz=250_000.0,
                    fs=1_800_000, seed=3) -> np.ndarray:
    """TMO downlink whose timeslot 1 carries `frames` (432-bit type-4 speech bursts, one per TDMA frame)."""
    rng = np.random.default_rng(seed)
    scr = cd.scrambler_init_tmo(mcc, mnc, cc)
    slots = (len(frames) + 8) * 4 + 80
    mod = Modulator()
    syms = [mod.symbols(rng.integers(0, 2, 20).astype(np.uint8))]
    sdu = pad(np.zeros(2, dtype=np.uint8), 124)
    todo = list(frames)
    for s in range(slots):
        tn, fn, mn = s % 4 + 1, (s // 4) % 18 + 1, (s // 72) % 60 + 1
        if fn == 18 and tn == 1:
            burst = build_burst("SB", scr, sb=sync_pdu(cc, tn - 1, fn, mn, mcc, mnc), aach=aach_bits(0, 0, 0),
                                bkn2=sysinfo_pdu(1020, 3, 0, 4242))
        elif tn == 1 and fn > 2 and todo:
            burst = build_burst("NDB1", scr, aach=aach_bits(1, 5, 5), traffic=todo.pop(0))
        else:
            burst = build_burst("NDB2", scr, aach=aach_bits(0, 0, 0), bkn=sdu, bkn2=sdu)
        syms.append(mod.symbols(burst))
    sym = np.concatenate(syms)
    up = np.zeros(len(sym) * phy.SPS, dtype=complex)
    up[:: phy.SPS] = sym
    tx = signal.lfilter(phy.rrc_taps(), 1.0, up)
    wide = signal.resample_poly(tx, fs // phy.FS_WORK, 1)
    wide = wide * np.exp(2j * np.pi * (offset_hz + cfo_hz) * np.arange(len(wide)) / fs)
    sigma = np.sqrt(np.mean(np.abs(wide) ** 2) / 10 ** (snr_db / 10) / 2)
    wide = wide + sigma * (rng.standard_normal(len(wide)) + 1j * rng.standard_normal(len(wide)))
    return wide.astype(np.complex64)
