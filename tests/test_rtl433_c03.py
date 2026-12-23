"""Tests of the rtl_433 devices ported in chunk c03 (current_cost ... en2058): unit vectors from the comments of the
C sources, the ``codes_test`` files of rtl_433_tests and real captures (skipped when the data is not available, see
``tests/rtl433_harness.py``).
"""
import json
import math

import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import BitBuffer, get_devices, registry

registry.STRICT = True

C03_KEYS = ["current_cost", "danfoss_CFR", "deltadore_x3d", "dickert_pwm", "digitech_xc0324", "directv",
            "dish_remote_6_3", "dsc_security", "dsc_security_ws4945", "eberle_instat868r1", "ec3k", "ecodhome",
            "ecoeye", "ecowitt", "efergy_e2_classic", "efergy_optical", "elero", "elro_db286a", "elsner_solexa",
            "elster_power_meter", "elster_power_meter2", "elv_em1000", "elv_ws2000", "emax", "emontx",
            "emos_e6016", "emos_e6016_rain", "en2058", "eurochron_efth800"]


def decode(key, code):
    dev = get_devices(keys=[key])[0]
    n = dev.account(BitBuffer.from_code(code))
    return n, dev.events


def test_all_registered():
    keys = {d.key for d in registry.all_templates()}
    assert set(C03_KEYS) <= keys
    for k in C03_KEYS:
        assert registry._TEMPLATES[k].protocol_num > 0, k


# --------------------------------------------------------------------------------------- vectors from the C comments
def test_danfoss_cfr():
    code = "{255}2aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa365ca9a6936c4da6a96a6b294f1972b2"
    n, ev = decode("danfoss_CFR", code)
    assert n == 1 and ev[0]["model"] == "Danfoss-CFR" and ev[0]["mic"] == "CRC"
    assert ev[0]["id"] == 0x111E and ev[0]["switch"] == "TIMER"          # nibbles E02 111E C 4 6616 7C14 B02C
    assert math.isclose(ev[0]["temperature_C"], 0x16 + 0x66 / 256, abs_tol=1e-3)
    assert math.isclose(ev[0]["setpoint_C"], 0x14 + 0x7C / 256, abs_tol=1e-3)


def test_danfoss_bad_crc():
    code = "{255}2aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa365ca9a6936c4da6a96a6b294f1972b2".replace("936c4da6", "936c4db6")
    n, ev = decode("danfoss_CFR", code)
    assert n == 0 and not ev


def test_ecodhome_transmitter():
    n, ev = decode("ecodhome", "{144}aaaaaa2dd48c74d4b93eb32238445155" + "0000")
    assert n == 1
    e = ev[0]
    assert e["model"] == "EcoDHOME-Transmitter" and e["id"] == 0x8c74d4b9 - (1 << 32) and e["message_type"] == 0x3eb3
    assert e["power_W"] == 1519.0 and e["raw"] == 0x223844 and e["mic"] == "CHECKSUM"


def test_efergy_e2_classic():
    for code, amps in (("{65}0cc055604a41030f8", 4.64), ("{65}0cc055605c9408798", 185.16)):
        n, ev = decode("efergy_e2_classic", code)
        assert n == 1 and ev[0]["model"] == "Efergy-e2CT" and ev[0]["interval"] == 18
        assert abs(ev[0]["current"] - amps) < 0.01 and ev[0]["learn"] == "NO"


def test_elro_db286a():
    row = "{33}37f62a6c80"
    n, ev = decode("elro_db286a", "/".join([row] * 5))
    assert n == 1 and ev[0] == {"model": "Elro-DB286A", "id": "37f62a6c"}
    assert decode("elro_db286a", "/".join([row] * 4))[0] == 0  # needs 5 repeats


def test_emos_e6016_rain():
    row = "{73}555a75cb13cfffffd60"
    n, ev = decode("emos_e6016_rain", "/".join([row] * 3))
    assert n == 1
    assert ev[0]["model"] == "EMOS-E6016R" and ev[0]["id"] == 0x34 and ev[0]["battery_ok"] == 1
    assert ev[0]["rain_mm"] == 0.0 and ev[0]["mic"] == "CHECKSUM"


def test_emos_e6016_comment_example():
    row = "{120}555a7c006aa560e73f36daff5d38ff"
    n, ev = decode("emos_e6016", "/".join([row] * 3))
    assert n == 1 and ev[0]["model"] == "EMOS-E6016" and ev[0]["id"] == 255 and ev[0]["radio_clock"] == "2021-05-21T07:49:35"


def test_ec3k_comment_example():
    code = ("{550}d4018c7e67bf2e4b15f2b3b404fc2bdace27e30ba759a5be0edcbff0f5e2b070f59d89ec5459cef2a6cddb6adf8c4e48"
            "7546309633d08e4a092fba1d16749519e5de63c5c0")
    n, ev = decode("ec3k", code)
    assert n == 1
    e = ev[0]
    assert e["model"] == "Voltcraft-EC3k" and e["id"] == 0xbb9b and e["reset_counter"] == 4 and e["flags"] == 8
    assert abs(e["power"] - 90.2) < 1e-6 and abs(e["power_max"] - 186.5) < 1e-6 and e["time_total"] == 64942080
    assert e["time_on"] == 57501776 and abs(e["energy"] - 754.518) < 1e-3 and abs(e["energy2"] - 1.86) < 1e-3


def _ws2000_encode(nibbles):
    """Bits of a ELV WS 2000 message: 11 preamble bits (0000000 0001), then per nibble 4 LSB-first bits + 1 stop bit."""
    bits = "00000000001"
    for nb in nibbles:
        bits += "".join(str((nb >> i) & 1) for i in range(4)) + "1"
    return bits


def _code(bits):
    pad = "0" * (-len(bits) % 8)
    return "{%d}%s" % (len(bits), format(int(bits + pad, 2), "0%dx" % ((len(bits) + len(pad)) // 4)))


def test_elv_ws2000_synthetic():
    # type 1 (thermo/hygro): nibbles type, code/sign, temp 0.1/1/10 C, humidity 0.1/1/10 %, then check (XOR of all
    # previous nibbles) and sum (sum of all nibbles up to the check nibble, plus 5)
    dec = [1, 0x2, 3, 1, 2, 5, 6, 4]  # id 2, 21.3 C, 46.5 %
    data = dec
    chk = 0
    for d in data:
        chk ^= d
    data = data + [chk]
    s2 = sum(data) & 0xFF
    n, ev = decode("elv_ws2000", _code(_ws2000_encode(data + [(s2 + 5) & 0xF])))
    assert n == 1, ev
    assert ev[0]["model"] == "ELV-WS2000" and ev[0]["id"] == 2
    assert abs(ev[0]["temperature_C"] - 21.3) < 1e-3 and abs(ev[0]["humidity"] - 46.5) < 1e-3


def _em1000_row(payload9):
    bits = "0" * 18
    chk = 0
    for byte in payload9:
        bits += "".join(str((byte >> i) & 1) for i in range(8)) + "1"
        chk ^= byte
    bits += "".join(str((chk >> i) & 1) for i in range(8))
    return _code(bits + "0" * (14 * 8 - len(bits)))


def test_elv_em1000_synthetic():
    payload = [1, 7, 9, 0x10, 0x02, 0x34, 0x01, 0x78, 0x05]
    row = _em1000_row(payload)
    n, ev = decode("elv_em1000", "/".join([row] * 3))
    assert n == 1
    assert ev[0] == {"model": "ELV-EM1000", "id": 7, "seq": 9, "total": 0x210, "current": 0x134, "peak": 0x578}


# ------------------------------------------------------------------------------------- codes_test of rtl_433_tests
def _veq(a, b):
    if isinstance(a, float) or isinstance(b, float):
        return abs(a - b) < 1e-3 + 5e-6 * abs(b)
    return a == b


CODES = [("emos_e6016", ["emos_e6016"], False), ("lacrosse_ws6262", ["emax"], True), ("EcoEye", ["ecoeye"], False),
         ("Elsner-Solexa", ["elsner_solexa"], False), ("dickert_mahs", ["dickert_pwm"], False),
         ("eberle_instat868r1", ["eberle_instat868r1"], False), ("elero", ["elero"], False),
         ("elster", ["elster_power_meter", "elster_power_meter2"], False), ("en2058", ["en2058"], False),
         ("fuzhou_emax/RainWind", ["emax"], False)]


@pytest.mark.parametrize("dirname,keys,ignore_model", CODES)
def test_codes_files(dirname, keys, ignore_model):
    base = harness.tests_root() / "tests" / dirname
    if not (base / "codes_test.txt").is_file():
        pytest.skip("rtl_433_tests/%s not fetched" % dirname)
    codes = []
    for line in (base / "codes_test.txt").read_text().splitlines():
        line = line.split("#")[0].strip()
        if line.startswith("{"):
            codes.append(line)
    expected = [json.loads(x) for x in (base / "codes_test.json").read_text().splitlines() if x.strip()]
    got = []
    for c in codes:
        for k in keys:
            n, ev = decode(k, c)
            got += ev
    assert len(got) == len(expected)
    for e, g in zip(expected, got):
        e = {k: v for k, v in e.items() if k != "time"}
        if ignore_model:  # Lacrosse_WS6262 (old name in the file) vs Lacrosse-WS6262
            e.pop("model", None)
            g = {k: v for k, v in g.items() if k != "model"}
        assert list(e) == list(g), (e, g)
        assert all(_veq(g[k], e[k]) for k in e), (e, g)


# ------------------------------------------------------------------------------------------------ real captures
needs_data = pytest.mark.skipif(not harness.available(), reason="rtl_433_tests not available (RTL433_TESTS)")

# (directory under tests/, device keys when the devices are disabled by default else None, max captures)
CAPTURES = [
    ("DeltaDore-X3D", None, 1), ("EcoEye", None, 2), ("Elsner-Solexa", None, 1), ("Eurochron-EFTH800", None, 3),
    ("current_cost", None, 3), ("current_cost_envir", None, 3), ("danfoss", None, 2), ("directv", None, 2),
    ("dsc", None, 3), ("ec3k", None, 3), ("ecowitt/01", None, 2), ("efergy_e2_classic", None, 3),
    ("efergy_optical", None, 2), ("elero", None, 3), ("elster", None, 3), ("emontx", None, 3), ("en2058", None, 3),
    ("fuzhou_emax", None, 3), ("XC-0324", None, 3),
    ("elro/DB286A", ["elro_db286a"], 2), ("dish_remote_6.3", ["dish_remote_6_3"], 3),
    ("dickert_mahs", ["dickert_pwm"], 1),
]


@needs_data
@pytest.mark.parametrize("dirname,keys,limit", CAPTURES)
def test_captures(dirname, keys, limit):
    root = harness.tests_root() / "tests" / dirname
    if not root.is_dir():
        pytest.skip("directory %s not fetched" % dirname)
    caps = sorted(root.rglob("*.cu8"))
    if not caps:
        pytest.skip("no captures in %s" % dirname)
    caps = caps[:: max(1, len(caps) // limit)][:limit]
    devices = lambda: get_devices(keys=keys) if keys else None  # noqa: E731
    results = [harness.run_capture(p, devices=devices()) for p in caps]
    s = harness.summarize(results)
    assert s["expected"] > 0, s
    assert s["strict"] == s["expected"], [str(r.path) for r in results if r.strict != len(r.expected)]


@needs_data
def test_elv_ws2000_on_ws7000_capture():
    """The only captures in rtl_433_tests/elv_ws2000 are LaCrosse WS7000 sensors, whose frames the (disabled by default)
    WS 2000 decoder also parses: the shared temperature / pressure values must agree with the expected JSON."""
    path = harness.tests_root() / "tests" / "elv_ws2000" / "01" / "gfile001.cu8"
    if not path.is_file():
        pytest.skip("elv_ws2000 not fetched")
    res = harness.run_capture(path, devices=get_devices(keys=["elv_ws2000"]))
    assert len(res.got) == 1
    got, exp = res.got[0], res.expected[0]
    assert got["model"] == "ELV-WS2000" and got["subtype"].startswith("S2001I")
    assert abs(got["temperature_C"] - exp["temperature_C"]) < 0.01 and got["pressure_hPa"] == exp["pressure_hPa"]
    assert abs(got["humidity"] - exp["humidity"]) < 1.0
