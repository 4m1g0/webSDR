"""Radiosondes: checks and error correction, real frames, calibration maths, IQ to telemetry, tracker, exports, app."""
import asyncio
import json
import math
import random
import time
import xml.etree.ElementTree as ET

import numpy as np
import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from websdr.apps.sonde import dfm, fec, geo, imet, meteomodem, rs41, synth
from websdr.apps.sonde.app import SECTIONS, SondeApp
from websdr.apps.sonde.dsp import gfsk_phase
from websdr.apps.sonde.receiver import Receiver
from websdr.apps.sonde.tracker import Tracker, to_csv, to_gpx, to_kml
from websdr.device import DeviceManager, SyntheticDevice
from websdr.server import create_shell

FS, CENTER = 240_000, 403.0e6

# Off the air, from the sample recordings of the rs1729/RS and projecthorus/radiosonde_auto_rx projects, received with this decoder and
# compared with what the decoders of those projects say.  RS41 L1830070 in flight, de-whitened; calibration table and measurement block of
# RS41 N3920808 (reference: 26.2 C, 39.2 %); a frame of an M10 without GPS fix (reference: serial 803-2-10732, 23.6 C).
REAL_RS41 = bytes.fromhex(
    "8635f44093df1a60cd1f6b2246dc44e1f4b51b0f4b4bf4aa8081ee36fe5b43a07b9ca632732fe825e95ee7052bf00aec48d2e41c454515510f7928640c4c3138"
    "33303037301b0000010000130000360007320942339abac28ed24e42c37b1b42f86f517c777a2a3d4c02dffd010ce702f92d082c3a07f04108ce1102defd010e"
    "e7020000000000000000000000000000004c817c1e400730a9920205f715f81ff814f61df9029319f90c931af7ff00ff00ff000d3a7d59b3e33901ffa14e3012"
    "9615004ffc7006b188ffd9278c07a686005a33630ea758ff34000000d57000e84a6e1da7fe00c277be0814db0038c73a1c8312017a46a007d050ffff00000000"
    "00000000000000000000000000000000b1cf7b15099d6e19a7aa750765a7471b27ff3e048303080315d6b676110000000000000000000000000000000000ecc7")
REAL_CAL = bytes.fromhex(
    "5e6e803e0300000e00000000004e33393230383038f54e000058021205b43ca406148732000000ffff0000010003c113e8030004000700bf0291b3000600803b"
    "44008089440000000000003c422ae973c35f28403ebb9209374a01a43f8e144abe18a31e3c000000000000000000000000000000008ec43042ef9ea240e17929"
    "bb52980fc05fc41e41c39f67c0e96b5942339abac28ed24e42c37b1b42f86f5143f037bdc3a8c51241933d9c41eb41164314e816c345288cc3094b36434ff64a"
    "456f3a7f45869169c3f1afac438d3748437b1fc2c3871a62c50000000054d76143f40c69c3000000000000000000000000000000008920bac200000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000002ae973c35f28403ebb920937f853ab3f50a20ebc66e0393c000000"
    "000000000000000000000000000000000000ffffffc6009d9230420000000000cdcccc3dbdff4bbf47499ebd6636b1335b398bb71b8af13900e0aa44f085493c"
    "0000003f000090400000a03f000000003333333f68912d3f0000803f0000000000000000e6967e3f97829bb8aa392330e416cd29b5265aa2fdeb021aec51383e"
    "3333333f00000000000000000000000000000000000000000000000000000000f67f74403b3682bfe52f983d00010001c1da05be0185b83e0000004068b1b141"
    "a2d9b14100004040ffffffc6ffffffc6ffffffc6ffffffc6525334312d534700000052534d343132000000004e32373332343334003030303030303030303000"
    "00000030303030303030300000812300001a02000239c5b53fa90000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000000000000000000000000000000000d5caa43d5da365397f872239000000000000000009feb7bcc896"
    "e53e31991abf12dada3eb68468c167555742d6c5aac1849ec7c1fdbc3e411e164cc27cb88b41bb32f44100000000000000000000000000000000030001001400"
    "c80046003c0005003c0018019e62d5b86c9c07b1003c88770000000000000000ffff4e010000000020262d0102050000")
REAL_PTU = bytes.fromhex(
    "bcd3024a05022dee02fc5608cb4b07005608ffc0024b05022eee02000000000000000000000000000000")
REAL_M10 = bytes.fromhex(
    "649f2000000000000000000046503ffffff400000000000249f00000000500120800000000000000000000000000a77bc6719997090f8c090100272400000019"
    "a5f209f20961031e5b0b0100080013000000000000e50f1a008201ff00021483dc22a3eef8")

def rx_run(rx, iq, block=24000):
    out = []
    for i in range(0, len(iq), block):
        out += rx.process(iq[i:i + block])
    return out


def noise(n, sigma, seed=1):
    r = np.random.default_rng(seed)
    return (sigma / math.sqrt(2) * (r.standard_normal(n, np.float32) + 1j * r.standard_normal(n, np.float32))).astype(np.complex64)


def sigma_for(cn_db, amp=1.0, bw=10e3):
    """Noise for a carrier to noise ratio in ``bw``."""
    return amp * 10 ** (-cn_db / 20) * math.sqrt(FS / bw)


def shift(x, hz):
    return (x * np.exp(2j * np.pi * hz / FS * np.arange(len(x)))).astype(np.complex64)


def pad(x, before=0.3, after=1.0):
    return np.concatenate((np.zeros(int(before * FS), np.complex64), x, np.zeros(int(after * FS), np.complex64))).astype(np.complex64)


CAL = synth.calibration(403e6)
POS = (48.1, 11.5, 20000.0, 3.0, -12.0, 5.0)


def rs41_frames(n, serial="X1234567", first=100, fr=None):
    lat, lon, h, vn, ve, vu = POS
    for i in range(n):
        f = rs41.make_frame(serial, first + i, 1782045000 + i, geo.geo_to_ecef(lat, lon, h), geo.neu_to_ecef(lat, lon, vn, ve, vu), 9,
                            synth.counts(-30, 40, 55), 0, CAL, (first + i) % 51)
        yield rs41.chips(f)


def rs41_iq(n, sign=1, **kw):
    one = [np.exp(1j * sign * gfsk_phase(c * 2.0 - 1, FS / rs41.BAUD, rs41.DEVIATION, FS, 0.5)) for c in rs41_frames(n, **kw)]
    return np.concatenate([np.concatenate((x, np.zeros(FS - len(x)))) for x in one]).astype(np.complex64)


# ---------------------------------------------------------------- checks and error correction

def test_checksums():
    assert fec.crc16(b"123456789") == 0x29B1                    # CRC-16/CCITT-FALSE
    assert fec.crc16(b"123456789", 0x1D0F) == 0xE5CC            # CRC-16/AUG-CCITT, the one of the iMet
    f = REAL_M10
    assert fec.m10_check(f[:-2]) == f[-2] << 8 | f[-1]


def test_reed_solomon_up_to_capability():
    rng = random.Random(4)
    for trial in range(60):
        cw = fec.rs_encode([rng.randrange(256) for _ in range(fec.RS_K)])
        assert not any(fec.syndromes(cw))
        era = rng.randrange(0, 25)
        err = (24 - era) // 2 if trial % 2 else rng.randrange(0, (24 - era) // 2 + 1)
        pos = rng.sample(range(255), era + err)
        bad = cw.copy()
        for p in pos[era:]:
            bad[p] ^= rng.randrange(1, 256)
        for p in pos[:era]:
            bad[p] = rng.randrange(256)
        good, _ = fec.rs_decode(bad, pos[:era])
        assert (good == cw).all()
    refused = 0
    for _ in range(20):                                         # one too many: refuse, do not invent
        bad = cw.copy()
        for p in rng.sample(range(255), 13):
            bad[p] ^= rng.randrange(1, 256)
        refused += fec.rs_decode(bad) is None
    assert refused == 20


def test_hamming():
    n = np.arange(16)
    d = (fec.HAMMING[:, None] != fec.HAMMING[None]).sum(axis=2)
    assert set(d[~np.eye(16, dtype=bool)]) == {4, 8}
    for i in range(8):                                          # any single error, also as the weakest of the word
        soft = fec.HAMMING * 2.0 - 1
        soft[:, i] *= -1
        got, bad = fec.hamming_decode(soft)
        assert (got == n).all() and bad == 16


# ---------------------------------------------------------------- RS41 frames

def test_real_rs41_frame():
    raw = np.frombuffer(REAL_RS41, np.uint8)
    assert len(raw) == 320 and bytes(raw[:8]) == rs41.HEADER_BYTES
    assert rs41.correct(raw)[1] == 0                            # both codewords of a real sonde are clean
    assert set(rs41.blocks(raw)) == {0x7928, 0x7A2A, 0x7C1E, 0x7D59, 0x7B15, 0x7611}
    m = rs41.Rs41({}).decode(raw)
    assert (m["serial"], m["frame"], m["sats"], m["battery"]) == ("L1830070", 3172, 8, 2.7)
    assert time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(m["t"])) == "2015-08-02 11:59:08"
    assert (round(m["lat"], 4), round(m["lon"], 4), round(m["alt"], 1)) == (46.0189, 16.3473, 14035.8)
    rng = random.Random(2)
    bad = raw.copy()
    for cw in (0, 1):
        for p in rng.sample(rs41._positions(cw, 320).tolist(), 12):
            bad[p] ^= rng.randrange(1, 256)
    fixed, n = rs41.correct(bad)
    assert n == 24 and (fixed == raw).all()


def test_rs41_whitening_header():
    # the 64 symbol header is the whitened form of the first eight bytes
    air = rs41.whiten(np.frombuffer(rs41.HEADER_BYTES, np.uint8))
    assert "".join(map(str, np.unpackbits(air, bitorder="little"))) == rs41.HEADER


def test_rs41_calibration_maths():
    cal = rs41.Calibration()
    for i in range(51):
        assert rs41.ptu(REAL_PTU, cal, 69.0).keys() <= {"temp"} or i > 40
        cal.add(i, REAL_CAL[16 * i:16 * i + 16])
    r = rs41.ptu(REAL_PTU, cal, 69.0)
    assert r["temp"] == pytest.approx(26.2, abs=0.05) and r["humidity"] == pytest.approx(39.2, abs=0.05) and "pressure" not in r
    assert cal.text(0x218, 10) == "RS41-SG"
    assert rs41.saturation_pressure(20.0) == pytest.approx(2339, rel=2e-3)
    for h, p in ((0, 1013.25), (5000, 540.2), (15000, 120.4), (25000, 25.1), (35000, 5.6)):           # standard atmosphere tables
        assert rs41.standard_pressure(h) == pytest.approx(p, rel=0.01)
    cal = rs41.Calibration()
    for i in range(51):
        cal.add(i, CAL[16 * i:16 * i + 16])
    for t, rh, p in ((21.0, 60.0, 990.0), (-45.0, 12.0, 80.0), (-60.0, 5.0, 9.0)):
        d = b"".join(c.to_bytes(3, "little") for c in synth.counts(t, rh, p)) + bytes(6)
        r = rs41.ptu(d, cal, 1000.0)
        assert r["temp"] == pytest.approx(t, abs=0.02) and r["humidity"] == pytest.approx(rh, abs=0.1) and r["pressure"] == pytest.approx(p, rel=1e-3)


def test_ecef():
    assert geo.geo_to_ecef(0, 0, 0) == pytest.approx((6378137, 0, 0))
    assert geo.geo_to_ecef(90, 0, 0)[2] == pytest.approx(6356752.314)
    rng = random.Random(1)
    for _ in range(200):
        p = rng.uniform(-90, 90), rng.uniform(-180, 180), rng.uniform(-400, 45000)
        la, lo, h = geo.ecef_to_geo(*geo.geo_to_ecef(*p))
        assert la == pytest.approx(p[0], abs=1e-8) and h == pytest.approx(p[2], abs=1e-3)
        assert abs((lo - p[1] + 180) % 360 - 180) * math.cos(math.radians(la)) < 1e-8
        v = [rng.uniform(-50, 50) for _ in range(3)]
        assert geo.ecef_to_neu(p[0], p[1], geo.neu_to_ecef(p[0], p[1], *v)) == pytest.approx(v)
    # a sonde 10 km east and 10 km higher is seen at about 45 degrees
    d, b, e, s = geo.look((0, 0, 0), 0, math.degrees(10e3 / 6378137), 10e3)
    assert d == pytest.approx(10, rel=0.01) and b == pytest.approx(90) and e == pytest.approx(45, abs=0.1) and s == pytest.approx(14.1, abs=0.1)


# ---------------------------------------------------------------- other formats

def test_real_m10_frame_and_repair():
    m = meteomodem.decode_m10(REAL_M10)
    assert m["serial"] == "M10-803-2-10732" and m["temp"] == pytest.approx(23.6, abs=0.05) and "lat" not in m
    c = meteomodem.chips(REAL_M10)[len(meteomodem.HEADER):]
    raw = c[1::2]
    ref, n = meteomodem.repair(raw, np.ones(len(raw)))
    assert ref == REAL_M10 and n == 0
    rel = np.random.default_rng(1).uniform(1, 2, len(raw))
    bad = raw.copy()
    for i in (100, 333):
        bad[i] ^= 1
        rel[i] = 0.1
    assert meteomodem.repair(bad, rel) == (REAL_M10, 2)


def m20_frame(number=9):
    import struct
    b = bytearray(0x46)
    b[0], b[1], b[0x15], b[0x26], b[0x43] = 0x45, 0x20, number, 200, 8
    struct.pack_into("<3H", b, 2, 30000, 1 << 12 | 2300, 1500)
    b[8:11] = (2012345).to_bytes(3, "big")
    struct.pack_into(">2h", b, 0x0B, -450, 617)
    b[0x0F:0x12] = (123456).to_bytes(3, "big")
    b[0x12:0x15] = (29 | 1 << 7 | 1234 << 10 | 1 << 23).to_bytes(3, "little")
    struct.pack_into(">hHii", b, 0x18, 500, 2400, 48100000, -11500000)
    p = int(55.5 * 4096)
    b[0x24], b[0x25], b[0x16], b[0x2F:0x31] = p >> 8 & 255, p >> 16, p & 255, (40000).to_bytes(2, "little")
    return bytes(b)


@pytest.mark.parametrize("sign", (1, -1))
def test_m10_m20_from_iq(sign):
    """The values expected of the M20 are those that m20mod of radiosonde_auto_rx prints for the same signal."""
    parts = []
    for f, baud in [(m20_frame(i), 9600.0) for i in range(3)] + [(REAL_M10, 9615.3)] * 2:
        c = np.concatenate(([1, 0] * 60, meteomodem.chips(f), [1, 0] * 60))
        parts.append(np.exp(1j * sign * gfsk_phase(c * 2.0 - 1, FS / baud, meteomodem.DEVIATION, FS, 1.0)))
    y = shift(pad(np.concatenate(parts)), 31e3 + 2500)
    m = rx_run(Receiver(CENTER, FS, auto=False, manual=CENTER + 31e3), y + noise(len(y), sigma_for(14)))
    a, b = [x for x in m if x["type"] == "M20"], [x for x in m if x["type"] == "M10"]
    assert [x["frame"] for x in a] == [0, 1, 2] and len(b) == 2 and b[0]["serial"] == "M10-803-2-10732"
    a = a[-1]
    assert a["serial"] == "M20-206-2-11234" and (a["lat"], a["lon"], a["alt"]) == (48.1, -11.5, 20123.45)
    assert a["speed"] == pytest.approx(7.63668, abs=1e-4) and a["course"] == pytest.approx(323.8954, abs=1e-3) and a["climb"] == 5
    assert a["temp"] == pytest.approx(-26.8, abs=0.05) and a["humidity"] == pytest.approx(16.3, abs=0.05) and a["pressure"] == pytest.approx(55.5)
    assert abs(a["freq"] - CENTER - 33.5e3) < 300


def test_imet_from_iq():
    parts = []
    for i in range(3):
        a = imet.modulating(imet.make_ptu(7 + i, 250.5, -41.25, 33.5, 5.8) + imet.make_gps(40.5, -100.25, 9876, 8, 12, 34, 50 + i), FS)
        parts += [np.exp(2j * np.pi * imet.DEVIATION * np.cumsum(a) / FS), np.ones(FS // 5)]
    y = shift(pad(np.concatenate(parts)), 25e3 - 1500)
    m = rx_run(Receiver(CENTER, FS, auto=False, manual=CENTER + 25e3), y + noise(len(y), sigma_for(16)))
    assert [x["frame"] for x in m] == [7, 8, 9]
    m = m[-1]
    assert m["type"] == "iMet" and m["clock"] == "12:34:52" and m["serial"] == "IMET-403.0" and m["sats"] == 8
    assert (m["lat"], m["lon"], m["alt"], m["temp"], m["humidity"], m["pressure"]) == (40.5, -100.25, 9876, -41.25, 33.5, 250.5)


def test_dfm_from_iq_both_polarities():
    d = synth.SondeDemo(405.9e6, CENTER + 40e3)
    y = np.concatenate([d.render(CENTER, FS, np.arange(s * FS, (s + 1) * FS)) for s in range(60, 76)]) / 0.02
    for sign, z in ((1, y), (-1, np.conj(y))):
        z = z + noise(len(z), sigma_for(10), 3)
        m = [x for x in rx_run(Receiver(CENTER, FS, auto=False, manual=CENTER + sign * 40e3), z) if "lat" in x]
        assert len(m) >= 5 and {x["serial"] for x in m} == {"DFM-990001"}
        for x in m:                                             # position against the simulated flight at the same moment of its clock
            t = x["t"] - synth.EPOCH - 3600
            la, lo, h, *_ = d.f2.at(t)
            assert abs(x["lat"] - la) < 0.004 and abs(x["lon"] - lo) < 0.01 and abs(x["alt"] - h) < 210
        assert m[-1]["temp"] == pytest.approx(synth.weather(m[-1]["alt"])[0], abs=1.5) and m[-1]["sats"] == 9


# ---------------------------------------------------------------- IQ to RS41 telemetry

def check_rs41(m):
    assert m["serial"] == "X1234567" and m["ecc"] >= 0
    assert (m["lat"], m["lon"]) == (pytest.approx(48.1, abs=1e-6), pytest.approx(11.5, abs=1e-6)) and m["alt"] == pytest.approx(20000, abs=0.02)
    assert m["speed"] == pytest.approx(math.hypot(3, 12), abs=0.02) and m["climb"] == pytest.approx(5, abs=0.02)
    assert m["t"] == 1782045000 + m["frame"] - 100


@pytest.mark.parametrize("cn,offset,sign,need", ((20, 5000, 1, 3), (12, -5000, -1, 3), (8, 1700, 1, 5), (6, 0, 1, 4)))
def test_rs41_from_iq(cn, offset, sign, need):
    """C/N in 10 kHz; the frequency given by hand is wrong by ``offset`` (up to two
    frames go by until the carrier has been measured)."""
    y = shift(pad(rs41_iq(5, sign)), -50e3 + offset)
    m = rx_run(Receiver(CENTER, FS, auto=False, manual=CENTER - 50e3), y + noise(len(y), sigma_for(cn), 5))
    assert len(m) >= need
    for x in m:
        check_rs41(x)
        assert abs(x["freq"] - (CENTER - 50e3 + offset)) < 300


def test_results_do_not_depend_on_blocks():
    y = shift(pad(rs41_iq(6)), 33e3)
    y = y + noise(len(y), sigma_for(8), 6)
    base = rx_run(Receiver(CENTER, FS), y)
    assert len(base) >= 4
    rng = np.random.default_rng(1)
    cuts = np.sort(rng.integers(0, len(y), 150))
    rx = Receiver(CENTER, FS)
    other = [m for part in np.split(y, cuts) for m in rx.process(part)]
    assert other == base == rx_run(Receiver(CENTER, FS), y, 100_003)


def test_drift_is_followed():
    x = pad(rs41_iq(12))
    n = np.arange(len(x)) / FS
    y = x * np.exp(2j * np.pi * (20e3 * n + 600 * n * n / 2))               # 600 Hz/s, 7 kHz in total
    m = rx_run(Receiver(CENTER, FS), y.astype(np.complex64) + noise(len(y), sigma_for(15)))
    assert len(m) >= 10 and m[-1]["freq"] - m[0]["freq"] > 5000


def test_two_at_once_found_automatically():
    a, b = rs41_iq(8), rs41_iq(8, -1, serial="Y7654321", first=200)
    y = pad(shift(a, -60e3) + 0.1 * shift(np.roll(b, 100_000), 45e3))       # 20 dB weaker
    y = y + noise(len(y), sigma_for(15, 0.1))
    rx = Receiver(CENTER, FS)
    m = rx_run(rx, y)
    n = {s: sum(x["serial"] == s for x in m) for s in ("X1234567", "Y7654321")}
    assert n["X1234567"] >= 6 and n["Y7654321"] >= 6 and sum(n.values()) == len(m)
    assert len(rx.channels) <= 3 and {round(c.freq / 1e3) for c in rx.channels if c.locked} == {402940, 403045}


def test_noise_and_voice_give_nothing():
    n = 20 * FS
    r = np.random.default_rng(3)
    t = np.arange(n) / FS
    voice = np.repeat(r.standard_normal(n // 48 + 1), 48)[:n] * (np.sin(2 * np.pi * 1.7 * t) > -0.3)
    voice = np.convolve(voice, np.hanning(120) / 60, "same")
    fm = np.exp(2j * np.pi * np.cumsum(2500 * voice) / FS)
    y = (shift(fm, 50e3) + 0.3 * np.exp(-2j * np.pi * 40e3 * t)).astype(np.complex64) + noise(n, sigma_for(20))
    rx = Receiver(CENTER, FS, manual=CENTER + 50e3)
    assert rx_run(rx, y) == [] and not any(c.locked for c in rx.channels)
    rx = Receiver(CENTER, FS, manual=CENTER)
    assert rx_run(rx, noise(n, 1.0, 9)) == [] and len(rx.channels) == 1       # and no carriers in plain noise


def test_channels_are_bounded():
    t = np.arange(2 * FS) / FS
    y = sum(np.exp(1j * (2 * np.pi * f * 1e3 * t + 4 * np.sin(2 * np.pi * 1000 * t + f))) for f in range(-105, 106, 15))
    rx = Receiver(CENTER, FS, max_channels=4)
    rx_run(rx, y.astype(np.complex64) + noise(len(y), 0.3))
    assert len(rx.carriers) > 4 and len(rx.channels) == 4


# ---------------------------------------------------------------- synthesizer

def test_demo_is_a_pure_function():
    d = synth.SondeDemo()
    for fs, c in ((2_400_000, 403.025e6), (1_024_000, 402.9e6)):
        idx = np.arange(7 * fs + 11, 7 * fs + 11 + fs // 4)
        y = d.render(c, fs, idx)
        parts = np.concatenate([synth.SondeDemo().render(c, fs, p) for p in np.array_split(idx, 7)])
        assert np.abs(y - parts).max() < 1e-4 and np.abs(y).max() > 0.01
    assert d.render(100e6, 2_400_000, np.arange(1000)) is None and d.render(434e6, 1_024_000, np.arange(1000)) is None


# ---------------------------------------------------------------- tracker and exports

def fly(tr, flight, step=5.0, end=9900.0, serial="T0000001", start=0.0):
    for t in np.arange(start, end, step):
        la, lo, h, vn, ve, vu = flight.at(t)
        tr.update({"type": "RS41", "serial": serial, "ecc": 0, "t": 1e9 + t, "lat": la, "lon": lo, "alt": h, "speed": math.hypot(vn, ve),
                   "course": geo.course(vn, ve), "climb": vu, "freq": 403e6}, 5e9 + t)
    return tr.sondes[serial]


def test_flight_phases_burst_and_landing():
    f = synth.Flight(40.47, -3.58, 630.0, 30800.0, 5.3, 0.0)
    true = f.at(9990)
    tr = Tracker()
    tr.home = (40.4, -3.7, 650.0)
    s = fly(tr, f, end=300)
    assert s.phase == "ground" and s.landing is None
    s = fly(tr, f, start=300, end=700)
    assert s.phase == "ascent" and s.landing is None            # too little wind seen
    s = fly(tr, f, start=700, end=3000)
    assert s.landing["if_now"] and not s.landing["measured"] and s.launch["alt"] == pytest.approx(630)
    s = fly(tr, f, start=3000, end=6600)
    assert s.phase == "descent" and s.burst["alt"] == pytest.approx(30800, abs=100) and s.landing["measured"] and not s.landing["if_now"]
    d = s.summary(5e9 + 6600, tr.home)
    assert geo.look((d["landing"]["lat"], d["landing"]["lon"], 0), true[0], true[1], 0)[0] < 1.5
    assert d["distance_km"] > 50 and 0 < d["elevation"] < 45 and 60 < d["bearing"] < 110
    s = fly(tr, f, start=6600)
    assert s.phase == "landed" and s.landing is None and s.track[-1][3] == pytest.approx(630, abs=1)


def test_tracker_robustness():
    f = synth.Flight(40.47, -3.58, 630.0, 30800.0, 5.3, 0.0)
    tr = Tracker()
    m = {"type": "DFM", "serial": "DFM-1", "ecc": 3, "freq": 403e6}
    assert tr.update(m, 100.0) is None and tr.update(m, 101.0) is not None          # weak checks: the serial must come twice
    assert tr.update({"type": "RS41", "serial": "Z", "ecc": -1, "freq": 1.0}, 1.0) is None
    s = fly(tr, f, start=1000, end=1500)
    n = len(s.track)
    bad = {"type": "RS41", "serial": s.serial, "ecc": 0, "t": 1e9 + 1500, "lat": -10.0, "lon": 100.0, "alt": 100.0, "freq": 403e6}
    tr.update(bad, 5e9)
    assert len(s.track) == n and s.track[-1][1] > 40            # one impossible jump is ignored
    fly(tr, f, start=0, end=100)
    assert len(s.track) == 17 and s.phase == "ground"       # the clock went back for good: another flight
    s = fly(tr, f, step=0.5, start=100)
    assert 2000 <= len(s.track) <= 4000 and [p[0] for p in s.track] == sorted(p[0] for p in s.track)
    for i in range(80):
        tr.update({"type": "RS41", "serial": f"A{i}", "ecc": 0, "freq": 403e6}, 6e9 + i)
    assert len(tr.sondes) == 50 and len(tr.listing(6e9 + 79 + 7 * 3600)) == 0


def test_exports():
    s = fly(Tracker(), synth.Flight(40.47, -3.58, 630.0, 30800.0, 5.3, 0.0), step=20, end=7000)
    s.info["subtype"] = "<b>&"
    rows = to_csv(s).splitlines()
    assert rows[0].startswith("time_utc,lat,lon") and rows[1].startswith("2001-09-09T01:46:40Z,40.47,-3.58,630.0") and len(rows) == 351
    ns = {"g": "http://www.topografix.com/GPX/1/1", "k": "http://www.opengis.net/kml/2.2"}
    g = ET.fromstring(to_gpx(s).encode())
    assert len(g.findall(".//g:trkpt", ns)) == 350 and [w.text for w in g.findall(".//g:wpt/g:name", ns)] == ["Burst", "Predicted landing (estimate)"]
    k = ET.fromstring(to_kml(s).encode())
    assert len(k.find(".//k:LineString/k:coordinates", ns).text.split()) == 350


# ---------------------------------------------------------------- app

def test_app_over_websocket():
    async def go():
        app = SondeApp(None)

        def make():
            d = SyntheticDevice(realtime=False)
            app.demo_install(d)
            return d
        app.manager = manager = DeviceManager(make)
        c = TestClient(TestServer(create_shell([app], manager)))
        await c.start_server()
        try:
            ws = await c.ws_connect("/sonde/ws")

            async def until(pred, on=None):
                while True:
                    m = await (on or ws).receive(timeout=20)
                    v = json.loads(m.data) if m.type == WSMsgType.TEXT else {"type": "S", "n": len(m.data)}
                    if pred(v):
                        return v
            s = await until(lambda v: v["type"] == "state")
            assert s["auto"] and s["manual_hz"] is None and s["home"] is None and s["sections"] == SECTIONS
            assert (await until(lambda v: v["type"] == "S"))["n"] == 15 + 1024
            await ws.send_json({"type": "home", "lat": 40.4, "lon": -3.7, "alt": 650})
            f = await until(lambda v: v["type"] == "frame" and v["serial"] == "DEMO0001")
            assert f["kind"] == "RS41" and f["point"][3] == pytest.approx(630, abs=1)
            v = await until(lambda v: v["type"] == "sondes" and v["sondes"] and "distance_km" in v["sondes"][0])
            assert v["sondes"][0]["serial"] == "DEMO0001"
            for bad in ({"type": "home", "lat": 95, "lon": 0}, {"type": "section", "name": "x"}, {"type": "manual", "freq_hz": -1},
                        {"type": "manual", "freq_hz": "x"}, {"type": "nonsense"}):
                await ws.send_json(bad)
                await until(lambda v: v["type"] == "error")
            j = await (await c.get("/sonde/api/sondes")).json()
            assert j["home"] == [40.4, -3.7, 650] and j["sondes"][0]["serial"] == "DEMO0001"
            for ext, mime in (("csv", "text/csv"), ("gpx", "application/gpx+xml"), ("kml", "application/vnd.google-earth.kml+xml")):
                r = await c.get(f"/sonde/api/track/DEMO0001.{ext}")
                assert r.status == 200 and r.content_type == mime and "sonde_DEMO0001" in r.headers["Content-Disposition"] and "40.47" in await r.text()
            assert (await c.get("/sonde/api/track/none.csv")).status == 404
            second = await c.ws_connect("/sonde/ws")            # a late client gets what there is
            t = await until(lambda v: v["type"] == "track", second)
            assert t["serial"] == "DEMO0001" and len(t["points"][0]) == 10
            await until(lambda v: v["type"] == "frame" and v.get("old"), second)
            await second.close()
            await ws.send_json({"type": "auto", "enabled": False})
            assert (await until(lambda v: v["type"] == "state" and not v["auto"]))["channels"] == []
            await ws.send_json({"type": "manual", "freq_hz": 402.7e6})
            s = await until(lambda v: v["type"] == "state" and v["channels"])
            assert s["manual_hz"] == 402.7e6 and s["channels"][0]["manual"] and s["hardware"]["center_hz"] == SECTIONS["middle"]
            await ws.send_json({"type": "manual", "freq_hz": 405.5e6})
            await until(lambda v: v["type"] == "state" and v["manual_hz"] == 405.5e6 and v["hardware"]["center_hz"] == SECTIONS["upper"])
            await ws.send_json({"type": "section", "name": "lower"})
            await until(lambda v: v["type"] == "state" and v["manual_hz"] is None and v["hardware"]["center_hz"] == SECTIONS["lower"])
            await ws.send_json({"type": "clear"})
            await until(lambda v: v["type"] == "cleared")
            page = await (await c.get("/sonde/")).text()
            assert '<header class="tool">' in page and (await c.get("/sonde/static/sonde.js")).status == 200
        finally:
            await app.shutdown()
            await c.close()
        assert not app.status()["running"]
    asyncio.run(asyncio.wait_for(go(), 50))
