"""DMR: channel codes against captured bursts and published vectors, bursts and calls end to end from IQ, voice path, app protocol.

The captured bursts and packets (REAL_*) are test vectors of ok-dmrlib (https://github.com/OK-DMR/ok-dmrlib), recorded from Hytera and
Motorola radios; none of them was made with the encoder of this package.
"""
import asyncio
import json

import numpy as np
import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from tetra_sdr.codec import find_compiler
from websdr.apps.dmr import coding as C
from websdr.apps.dmr import parser as P
from websdr.apps.dmr import synth as S
from websdr.apps.dmr.app import DEFAULT_CHANNEL, HW_OFFSET, DmrApp, _cell
from websdr.apps.dmr.dsp import KINDS, SYNC, Demod, Framer, sync_symbols
from websdr.apps.dmr.tracker import Link
from websdr.apps.dmr.voice import Vocoder, frame_bits, frame_errors, voice_frames
from websdr.device import DeviceManager
from websdr.server import create_shell

FS = 1_024_000
REAL_CSBK = "55e105fbbde427040a68305294fdff57d75df5dcae42369824097da3bedb329255"
REAL_LC = "015149880ba01b3816406c80c46d5d7f77fd757e32990118206005a02341391033"
REAL_TMS = ("7abc3520240678e3a3436a8b55bdff57d75df5d55ed179b2304122624d0589a7bc", "430d22106233407c00b0219a55ddff57d75df5d6f1492a46d43d20c20b8291214b",
            "008a00da01b401400330180015ddff57d75df5d6f104025802700ae0250010001e")
TRELLIS = ("0010100000101111111000101011010111010010111111110010001011100010011101100010111100111110110100100111001000101110111110100001001000"
           "100010011100101111101100101111001000101001011100100010111101110010", "006200014100480019804a00200054004100")


def b01(s):
    return np.array([int(c) for c in s], np.uint8)


# ------------------------------------------------------------------ codes

CODES = [(C.HAMMING_7_4, 3), (C.HAMMING_13_9, 3), (C.HAMMING_15_11, 3), (C.HAMMING_16_11, 4), (C.HAMMING_17_12, 3), (C.GOLAY_20_8, 8), (C.QR_16_7, 6),
         (C.GOLAY_23_12, 7)]


@pytest.mark.parametrize("code,dmin", CODES)
def test_block_codes_distance_and_correction(code, dmin):
    words = code.encode((np.arange(1 << code.k)[:, None] >> np.arange(code.k)[::-1]) & 1)
    assert words[1:].sum(axis=1).min() == dmin                      # the known minimum distance of each code
    rng = np.random.default_rng(1)
    for n in range(code.t + 1):
        w = words[rng.integers(0, len(words), 200)]
        flip = np.argsort(rng.random(w.shape), axis=1) < n
        got, err = code.decode(w ^ flip)
        assert (got == w).all() and (err == n).all()


def test_sync_words():
    for data, voice in SYNC.values():                               # TS 102 361-1 table 9.2: the voice word is the data word negated
        assert (sync_symbols(data) == -sync_symbols(voice)).all() and data ^ voice == 0xAAAAAAAAAAAA
    t = np.array([sync_symbols(SYNC[k][0]) for k in KINDS])
    assert (np.abs(t) == 3).all() and np.abs(t @ t.T / 216 - np.eye(5)).max() <= 0.5


def test_bptc():
    rng = np.random.default_rng(2)
    info = rng.integers(0, 2, 96, dtype=np.uint8)
    tx = C.bptc_encode(info)
    for n in (0, 1, 3, 5):
        bad = 0
        for _ in range(20):
            rx = tx.copy()
            rx[rng.choice(196, n, replace=False)] ^= 1
            got, e, ok = C.bptc_decode(rx)
            bad += not (ok and (got == info).all())
        assert bad <= (0 if n < 4 else 2)
    burst = tx.copy()
    burst[60:72] ^= 1                                               # 12 consecutive bits are spread by the interleaver
    assert (C.bptc_decode(burst)[0] == info).all()


def test_embedded_lc_real_and_errors():
    for coded, dst, src, flco in (("0300030a0f0006060f033a030c393530", 6, 2145007, 0), ("09001d17271e81b730060c9a9a8e09b1", 2504105, 250997, 3)):
        lc, e = C.emb_lc_decode(C.bits(bytes.fromhex(coded)))
        d = P.parse_lc(lc)
        assert e == 0 and (d["dst"], d["src"], d["flco"]) == (dst, src, flco)
        assert C.to_bytes(C.emb_lc_encode(lc)).hex() == coded
    for coded, first in (("2100122d8d1b3318305a5c2debb7c92d", 8), ("2114001200c350034b4b12ac568b74a0", 4)):
        assert C.emb_lc_decode(C.bits(bytes.fromhex(coded)))[0][0] == first
    lc, tx, rng = S.lc_voice(1234, 567890), C.emb_lc_encode(S.lc_voice(1234, 567890)), np.random.default_rng(3)
    for i in range(128):
        assert C.emb_lc_decode(tx ^ (np.arange(128) == i))[0] == lc
    fade = tx.copy()
    fade[40:48] ^= 1                                                # a whole column: one error in every row
    assert C.emb_lc_decode(fade)[0] == lc
    wrong = sum(C.emb_lc_decode(rng.integers(0, 2, 128, dtype=np.uint8))[0] is not None for _ in range(400))
    assert wrong == 0


def test_short_lc_and_cach():
    rx = b01("00110000001110010011000000110000010101011010111111110101011010101001")
    d = P.parse_short_lc(C.short_lc_decode(rx))
    assert d["type"] == "activity" and (C.short_lc_encode(C.short_lc_decode(rx)) == rx).all()
    null = C.short_lc_decode(b01("00000000000010010000000000000011000000110011000010011001101000000000"))
    assert null is not None and (C.short_lc_encode(null) == b01("00000000000010010000000000000011000000110011000010011001101000000000")).all()
    for s in ("000100000000000000000000000000010110", "000100000011000000001101101010100011"):
        assert C.crc8(b01(s)[:28]) == C.to_int(b01(s)[28:])
    info = C.from_int(0x1A5C3F7, 28)
    tx = C.short_lc_encode(info)
    for i in range(68):
        assert (C.short_lc_decode(tx ^ (np.arange(68) == i)) == info).all()
    pay = C.from_int(0x15A5A, 17)
    c = C.cach_encode(1, 0, 3, pay)
    for i in (0, 4, 8, 12, 14, 18, 22):
        at, tc, lcss, p, e = C.cach_decode(c ^ (np.arange(24) == i))
        assert (at, tc, lcss, e) == (1, 0, 3, 1) and (p == pay).all()


def test_trellis():
    sym = C.DIBIT_SYM[b01(TRELLIS[0]).reshape(98, 2) @ [2, 1]]
    info, dist = C.trellis_decode(sym)
    assert C.to_bytes(info).hex() == TRELLIS[1] and dist == 0 and (C.trellis_encode(info) == sym).all()
    rng = np.random.default_rng(4)
    ok = 0
    for _ in range(20):
        info = rng.integers(0, 2, 144, dtype=np.uint8)
        ok += (C.trellis_decode(C.trellis_encode(info) + rng.normal(0, 0.5, 98))[0] == info).all()
    assert ok >= 18


def test_rs_and_crcs():
    p = bytes.fromhex("00104000000928072220")[:9]
    for mask in (C.MASK_LC_HEADER, C.MASK_LC_TERM):
        cw = p + C.rs129_parity(p)
        assert C.rs129_decode(cw) == (p, 0)
        for i in range(12):
            for v in (1, 0x80, 0xFF):
                assert C.rs129_decode(bytes(b ^ (v if j == i else 0) for j, b in enumerate(cw))) == (p, 1)
        assert C.rs129_decode(cw[:9] + bytes(a ^ b for a, b in zip(cw[9:], mask)))[0] is None        # a wrong mask is an error
    for data, sn, crc in (("47004d00500054002e004a0047004100", 17, 459), ("2e00570047005400500044002e004a00", 16, 138), ("0001410048004f004a000000a197ccb4", 0, 447)):
        assert C.crc9(bytes.fromhex(data), sn, C.MASK9_R34) == crc
    for data, crc in (("d6790062620003bf000700000000000000000000", "210b9a3d"),
                      ("0600fb4f3d3f82afc6d80b42ce88668afc7d8b1807e83c308d95bb8be5dd59e95b2837e795af87005ae2a743535ca421601d", "c76ae25c")):
        assert C.crc32(bytes.fromhex(data)).hex() == crc


# ------------------------------------------------------------------ captured bursts

def dibits(hexa):
    return C.DIBIT_SYM[C.bits(bytes.fromhex(hexa)).reshape(-1, 2) @ [2, 1]].astype(np.float32)


def on_air(bursts):
    """Captured bursts sent by the test modulator as a base station would, on slot 1."""
    return S.repeater([dibits(h) if isinstance(h, str) else h for h in bursts], [], len(bursts) + 6)


def receive(iq, offset=-HW_OFFSET, block=102400, vocoder=None, cb=None):
    fr, lk, out = Framer(Demod(FS, offset)), Link(vocoder, 446e6, 0.0), []
    lk.on_call_audio = cb
    for i in range(0, len(iq), block):
        for b in fr.feed(iq[i:i + block]):
            out += lk.handle(b)
        out += lk.poll(fr.time, fr.lost)
        fr.lost.clear()
    return fr, lk, out


def add_noise(x, snr_db, seed=0):
    """``snr_db`` in 12.5 kHz, signal power 1."""
    rng = np.random.default_rng(seed)
    s = np.sqrt(FS / 12500 / 10 ** (snr_db / 10) / 2)
    return x + (s * (rng.standard_normal(len(x), np.float32) + 1j * rng.standard_normal(len(x), np.float32))).astype(np.complex64)


def test_captured_bursts_through_the_receiver():
    iq = S.modulate(on_air([REAL_CSBK, REAL_CSBK, *REAL_TMS, S.data_burst(9, C.bptc_encode(C.bits(S.IDLE)), 5)]), FS, -HW_OFFSET)
    fr, lk, out = receive(add_noise(iq, 20))
    assert lk.stats["crc_bad"] == 0
    assert [e["name"] for e in lk.events][:1] == ["Preamble"] and lk.events[0]["n"] == 2
    assert lk.events[-1]["name"] == "text message acknowledged (TMS)"
    _, lk, _ = receive(add_noise(S.modulate(on_air([REAL_LC] * 2 + [S.voice_burst(0, S.SILENCE * 3)]), FS, -HW_OFFSET), 20))
    (c,) = lk.calls
    assert c["encrypted"] and c["dst"] == 9 and c["group"]


# ------------------------------------------------------------------ messages

def test_lc_alias_gps_csbk():
    a = P.AliasAssembler()
    got = [a.feed(d["block"], d["data"]) for d in (P.parse_lc(bytes.fromhex(h)) for h in
           ("0400da005200340057", "050000420050002000", "060044006d00690074", "070000720069006900"))]
    assert got == [None, None, None, "R4WBP Dmitrii"]
    for fmt, text in ((0, "Ana, workshop 12345"), (1, "Muñoz 7"), (2, "Zoë 🚒 x"), (3, "Señal Ñ")):
        a = P.AliasAssembler()
        res = [a.feed(d["block"], d["data"]) for d in map(P.parse_lc, reversed(S.lc_alias(text, fmt)))]
        assert res[-1] == text and not any(res[:-1])
    for lat, lon in ((40.4168, -3.7038), (-33.86, 151.2)):
        g = P.parse_lc(S.lc_gps(lat, lon))
        assert abs(g["lat"] - lat) < 1e-4 and abs(g["lon"] - lon) < 1e-4 and g["error_m"] == 20
    assert P.parse_lc(bytes([0x80] + [0] * 8))["type"] == "protected"
    assert P.parse_lc(bytes([0, 0x22] + [0] * 7))["type"] == "unknown"                              # another manufacturer: not guessed
    u = P.parse_csbk(bytes.fromhex("93220102030405060708"))
    assert "0x13" in u["name"] and u["text"] == "93220102030405060708"
    g = P.parse_csbk(bytes([0xB1, 0]) + (0x123 << 12 | 0x8 << 8).to_bytes(3, "big")[:2] + (214).to_bytes(3, "big") + (1001).to_bytes(3, "big"))
    assert (g["name"], g["dst"], g["src"], g["channel"], g["ts"]) == ("TV_GRANT", 214, 1001, 0x123, 2)
    assert P.clean("a\x00b\x1b[31m\u202e<b>") == "a b [31m <b>"


def test_random_bytes_never_raise():
    rng = np.random.default_rng(6)
    for _ in range(1500):
        p = rng.bytes(12)
        P.parse_lc(p[:9]), P.parse_csbk(p, bool(p[0] & 1), rng.bytes(12)), P.parse_pi(p), P.parse_short_lc(C.bits(p)[:28])
        P.AliasAssembler().feed(0, p[:7])
        h = P.parse_data_header(p)
        d = rng.bytes(int(rng.integers(0, 60)))
        if h["dpf"] != 15:
            P.parse_packet(h, d)
            P.parse_packet({**h, "dpf": 2, "sap": 3}, d)
            P.parse_packet({**h, "dpf": 2, "sap": 4}, bytes([0x45]) + d[1:9] + b"\x11" + d[10:])
        P.parse_tms(d)


# ------------------------------------------------------------------ IQ to calls

CALL = S.repeater({2: S.call(9, 1234, 1.1)}, {}, 28)


@pytest.mark.parametrize("snr,off,inv,dev,ppm", [(30, 0, False, 1, 0), (7, 0, False, 1, 0), (12, 2000, False, 1, 0), (12, -2000, True, 1, 0), (12, 300, False, .8, 60),
                                                 (12, -300, False, 1.2, -60)])
def test_call_from_iq(snr, off, inv, dev, ppm):
    iq = add_noise(S.modulate(CALL, FS * (1 + ppm * 1e-6), -HW_OFFSET + off, invert=inv, dev=dev), snr, seed=snr)
    fr, lk, _ = receive(iq)
    (c,) = lk.calls
    assert (c["dst"], c["src"], c["group"], c["slot"], c["cc"], c["end"]) == (9, 1234, True, 1, 1, "terminator")
    assert abs(c["duration"] - 1.2) < 0.15 and c["encrypted"] is False and fr.pol == (-1 if inv else 1)
    assert abs(c["offset_hz"] - (-off if inv else off)) < 150 or abs(c["offset_hz"] - off) < 150
    assert c["ber"] < (0.03 if snr < 10 else 0.003)


@pytest.mark.parametrize("kind,slot,mode", [("MS", 1, "simplex"), ("TS1", 1, "direct"), ("TS2", 2, "direct")])
def test_single_radio(kind, slot, mode):
    iq = add_noise(S.modulate(S.mobile(S.call(77, 4321, 0.8, group=False, cc=3, kind=kind)), FS, -HW_OFFSET, tail=0.6), 12)
    _, lk, _ = receive(iq)
    (c,) = lk.calls
    assert (c["dst"], c["src"], c["group"], c["cc"], c["slot"], c["mode"], c["end"]) == (77, 4321, False, 3, slot, mode, "terminator")


def test_block_sizes_do_not_matter():
    iq = add_noise(S.modulate(CALL, FS, -HW_OFFSET), 12)
    res = {repr((list(lk.calls), lk.stats)) for lk in (receive(iq, block=n)[1] for n in (4099, 65536, 102400, len(iq)))}
    assert len(res) == 1


def test_late_entry_and_lost_signal():
    s = S.repeater(S.call(9, 1234, 2.2, headers=0, term=False), {}, 60)[:33 * 288]
    _, lk, out = receive(add_noise(S.modulate(s, FS, -HW_OFFSET, tail=1.2), 15))
    (c,) = lk.calls
    assert c["late_entry"] and c["dst"] == 9 and c["end"] == "signal lost" and 1.7 < c["duration"] < 2.1


def test_noise_and_other_signals_give_nothing():
    t = np.arange(FS * 4)
    fm = np.exp(1j * (2 * np.pi * -HW_OFFSET / FS * t + 3 * np.sin(2 * np.pi * 700 / FS * t))).astype(np.complex64)
    for x in (np.zeros(FS * 6, np.complex64), fm):
        _, lk, out = receive(add_noise(x, 0 if not x.any() else 20, seed=9))
        assert not out and not lk.calls and not lk.events and lk.stats["bursts"] == 0


def test_two_lone_voice_bursts_are_not_a_call():
    """What a false sync in noise looks like: a sync word and one field that happens to decode."""
    x = S.modulate(S.mobile(S.call(9, 1, 0.36, headers=0, kind="TS1")[:2]), FS, -HW_OFFSET, tail=1.5)
    _, lk, out = receive(add_noise(x, 15))
    assert lk.stats["bursts"] >= 2 and not out and not lk.calls


@pytest.mark.parametrize("rate,confirmed", [(7, False), (7, True), (8, True), (10, False)])
def test_text_messages(rate, confirmed):
    bursts = S.packet(S.udp(S.tms("Hola, ¿qué tal? <b>1</b>"), 4007), 1001, 1004, rate=rate, confirmed=confirmed)
    _, lk, _ = receive(add_noise(S.modulate(on_air(bursts), FS, -HW_OFFSET), 13))
    (m,) = lk.messages
    assert (m["text"], m["src"], m["dst"], m["group"]) == ("Hola, ¿qué tal? <b>1</b>", 1004, 1001, False)


def test_damaged_packet_is_not_shown_as_text():
    bursts = S.packet(S.udp(S.tms("Hola"), 4007), 1001, 1004)
    del bursts[-2]
    _, lk, _ = receive(S.modulate(on_air(bursts), FS, -HW_OFFSET))
    assert not lk.messages


# ------------------------------------------------------------------ voice

class FakeVocoder:
    available, reason = True, ""

    def __init__(self):
        self.frames, self.states = [], 0

    def prepare(self):
        pass

    def new_state(self):
        self.states += 1
        return self.states

    def decode(self, state, frames):
        self.frames += [f.copy() for f in frames]
        return np.repeat(frames[:, 3, 0].astype(np.int16) * 100 + 1000, 160)


def test_voice_frames_layout():
    rng = np.random.default_rng(8)
    b = rng.integers(0, 2, 264, dtype=np.uint8)
    assert (frame_bits(voice_frames(b)) == np.concatenate((b[:108], b[156:]))).all()
    sil = voice_frames(S_bits(S.SILENCE * 3))
    assert frame_errors(sil) == (0, 69)                             # the interleaver puts a valid Golay word in the first row


def S_bits(frames):
    x = C.bits(frames)
    return np.concatenate((x[:108], np.zeros(48, np.uint8), x[108:]))


@pytest.mark.parametrize("headers", [2, 0])
def test_voice_reaches_the_vocoder(headers):
    got, v = [], FakeVocoder()
    s = S.repeater(S.call(9, 1234, 1.8, headers=headers), {}, 40)
    _, lk, _ = receive(add_noise(S.modulate(s, FS, -HW_OFFSET), 20), vocoder=v, cb=lambda *a: got.append(a))
    ((call, pcm, rate),) = got
    assert rate == 8000 and pcm.dtype == np.int16 and len(pcm) == 160 * 90 == 160 * len(v.frames) and call["audio_s"] == 1.8 and v.states == 1
    assert (frame_bits(np.array(v.frames[:3])) == C.bits(S.SILENCE * 3)).all()
    assert sum(map(len, lk.live[1])) == (160 * 90 if headers else pytest.approx(160 * 90, abs=160 * 36)) and not lk.live[2]


@pytest.mark.parametrize("kw", [dict(so=0x40), dict(so=0x40, headers=0), dict(pi=bytes([0x21, 0x10, 5]) + bytes(7), so=0), dict(pi=bytes([0x21, 0x10, 5]) + bytes(7), headers=0)])
def test_encrypted_voice_never_reaches_the_vocoder(kw):
    got, v = [], FakeVocoder()
    _, lk, _ = receive(add_noise(S.modulate(S.repeater(S.call(9, 1234, 1.8, **kw), {}, 40), FS, -HW_OFFSET), 20), vocoder=v, cb=lambda *a: got.append(a))
    (c,) = lk.calls
    assert c["encrypted"] and not v.frames and not got and not lk.live[1] and c["audio_s"] == 0


def test_call_of_an_unknown_manufacturer_is_not_decoded():
    v = FakeVocoder()
    lc = bytes([0, 0x22, 0, 0, 0, 9, 0, 4, 1])
    s = S.repeater([S.lc_burst(lc)] * 2 + S.call(1, 2, 1.1, headers=0, term=False)[:6], {}, 16)
    receive(S.modulate(s, FS, -HW_OFFSET), vocoder=v)
    assert not v.frames


def test_vocoder_without_compiler_nor_system_library(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr("websdr.apps.dmr.voice.find_compiler", lambda: None)
    monkeypatch.setattr("ctypes.util.find_library", lambda _: None)
    v = Vocoder()
    assert not v.available and "compiler" in v.reason

    def failed(log):
        raise RuntimeError("no network")
    monkeypatch.setattr("websdr.apps.dmr.voice.ensure_compiler", failed)
    v.prepare()
    v._thread.join(5)
    assert not v.available and "no network" in v.reason


@pytest.mark.skipif(find_compiler() is None, reason="needs a C compiler")
def test_bundled_mbelib_is_built_once_and_decodes(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr("ctypes.util.find_library", lambda _: None)
    v = Vocoder()
    assert v.available and v.reason == ""
    monkeypatch.setattr("websdr.apps.dmr.voice.find_compiler", lambda: None)
    assert Vocoder().available                                         # from the cache
    got = []
    receive(add_noise(S.modulate(S.repeater(S.call(9, 1234, 1.8), {}, 40), FS, -HW_OFFSET), 20), vocoder=v, cb=lambda *a: got.append(a))
    ((call, pcm, rate),) = got
    assert rate == 8000 and len(pcm) == 160 * 90 and call["audio_s"] == 1.8
    assert np.abs(pcm.astype(int)).max() < 1000                        # the frames of the synthetic call are silence
    f = np.random.default_rng(1).integers(0, 2, (40, 4, 24), np.uint8)
    rms = []
    for gain in (0, 4, 8, 12):                                         # upper bits of the gain: the last four of the first word
        f[:, 0, 0] = 0
        f[:, 0, :0:-1] = C.GOLAY_23_12.encode(np.array([[0, 1, 0, 0, 1, 0, 0, 0] + [gain >> i & 1 for i in (3, 2, 1, 0)]], np.uint8))[0]
        rms.append(np.sqrt((v.decode(v.new_state(), f).astype(float) ** 2).mean()))
    assert rms[0] < 50 < 5 * rms[0] + 50 < rms[1] < rms[2] < rms[3]


# ------------------------------------------------------------------ demo and app

def test_demo_is_a_pure_function():
    d = S.DmrDemo()
    idx = np.arange(5 * FS, 5 * FS + 4000)
    a = d.render(d.freq_hz + 64e3, FS, idx)
    assert (S.DmrDemo().render(d.freq_hz + 64e3, FS, idx[1000:2000]) == a[1000:2000]).all()
    assert d.render(d.freq_hz + 600e3, FS, idx) is None and d.render(100e6, FS, idx) is None
    assert d.render(d.freq_hz - 700e3, 2.4e6, idx * 2) is not None and d.render(d.freq_hz, FS, np.arange(45 * FS, 45 * FS + 100)) is None


def test_csv_cells():
    assert _cell("=1+1") == "'=1+1" and _cell("Ana") == "Ana" and _cell(-3) == -3


def test_app_over_websocket():
    async def go():
        voc, audio = FakeVocoder(), []
        app = DmrApp(None, vocoder=voc)
        m = DeviceManager.demo(1, install=app.demo_install)
        app.manager = m
        app.on_call_audio = lambda *a: audio.append(a)
        c = TestClient(TestServer(create_shell([app], m)))
        await c.start_server()
        page = await (await c.get("/dmr/")).text()
        assert '<header class="tool">' in page and "static/dmr.js" in page
        ws = await c.ws_connect("/dmr/ws")

        async def until(pred, t=12.0):
            end = asyncio.get_running_loop().time() + t
            while True:
                r = await ws.receive(timeout=max(0.01, end - asyncio.get_running_loop().time()))
                v = json.loads(r.data) if r.type == WSMsgType.TEXT else r.data
                if isinstance(v, (dict, bytes)) and pred(v):
                    return v
        js = lambda kind, f=lambda v: True: lambda v: isinstance(v, dict) and v["type"] == kind and f(v)
        s = await until(js("state"))
        assert s["channel"]["freq_hz"] == DEFAULT_CHANNEL and s["voice"]["available"]
        h = await until(js("history"))
        assert h["calls"] == [] and h["active"] == []
        await ws.send_json({"type": "audio", "enabled": True})
        await ws.send_json({"type": "listen", "slot": 1})
        await until(js("call", lambda v: v["event"] == "start" and v["call"]["slot"] == 1))
        f = await until(lambda v: isinstance(v, bytes) and v[0] == ord("A"))
        assert int.from_bytes(f[1:5], "little") == 8000 and f[5] == 1 and len(f) > 6
        s = await until(js("state", lambda v: v["signal"]["locked"] and v["slots"][0]["call"]))
        assert s["signal"]["cc"] == 1 and s["signal"]["mode"] == "repeater" and s["signal"]["mer_db"] > 20 and not any(k[0] == "_" for k in s["slots"][0]["call"])
        e = await until(js("call", lambda v: v["event"] == "end"))
        assert e["call"]["alias"] == "Ana, workshop" and e["call"]["dst"] == 214
        assert len(audio) == 1 and audio[0][0]["id"] == e["call"]["id"]
        for bad in ({"type": "channel", "freq_hz": 5}, {"type": "channel", "freq_hz": "x"}, {"type": "listen", "slot": 3}, {"type": "zzz"}):
            await ws.send_json(bad)
            await until(js("error"))
        n = len((await (await c.get("/dmr/api/calls")).json())["calls"])
        text = await (await c.get("/dmr/api/calls?format=csv")).text()
        assert n >= 1 and text.startswith("id,t_start") and "Ana, workshop" in text
        assert (await c.get("/dmr/api/events?format=csv")).status == (await c.get("/dmr/api/messages")).status == 200
        await ws.send_json({"type": "channel", "freq_hz": 446.5e6})
        await until(js("state", lambda v: v["channel"]["freq_hz"] == 446.5e6))
        assert app.hw["center_hz"] == 446.5e6 + HW_OFFSET and not any(x.call for x in app.link.slots.values())
        await ws.send_json({"type": "clear"})
        await until(js("cleared"))
        assert not app.link.calls
        await ws.close()
        await c.close()
    asyncio.run(asyncio.wait_for(go(), 40))
