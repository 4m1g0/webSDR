"""Tests of the rtl_433 device ports of chunk c09 (silvercrest ... tpms_bmw_g3): unit tests built from the example
frames in the comments of the C sources (or from the ``codes_test`` fixtures of rtl_433_tests) and capture tests that
skip when the rtl_433_tests data is not available (see ``tests/rtl433_harness.py``)."""
import json
import os
import re

import numpy as np
import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import BitBuffer, get_devices, registry

registry.STRICT = True


def run(key, code_or_bb):
    """Feed one bit buffer to one device and return its events."""
    bb = BitBuffer.from_code(code_or_bb) if isinstance(code_or_bb, str) else code_or_bb
    dev = get_devices(keys=[key])[0]
    dev.account(bb)
    return dev.events


def rnd(v):
    if isinstance(v, float):
        return round(v, 3)
    if isinstance(v, list):
        return [rnd(x) for x in v]
    if isinstance(v, dict):
        return {k: rnd(x) for k, x in v.items()}
    return v


def one(key, code, **expected):
    ev = run(key, code)
    assert len(ev) == 1, ev
    for k, v in expected.items():
        assert rnd(ev[0][k]) == v, (k, ev[0])
    return ev[0]


def uart_encode(data: bytes) -> str:
    """UART 8n1 bits (start 0, 8 data bits LSB first, stop 1) as a '01' string."""
    out = ""
    for byte in data:
        out += "0" + format(byte, "08b")[::-1] + "1"
    return out


def row_from_bits(bits: str) -> BitBuffer:
    return BitBuffer.from_rows([bits])


def hex_bits(hexstr: str) -> str:
    return "".join(format(int(c, 16), "04b") for c in hexstr)


# ------------------------------------------------------------------------------------------------ registration
KEYS = ["silvercrest", "ss_sensor", "simplisafe_gen3", "smoke_gs558", "solight_te44", "somfy_iohc", "somfy_rts",
        "springfield", "srsmith_pool_srs_2c_tx", "steelmate", "telldus_ft0385r", "tfa_14_1504_v2", "tfa_303196",
        "tfa_30_3221", "tfa_30_3307", "tfa_30_390x", "tfa_drop_303233", "tfa_marbella", "tfa_pool_thermometer",
        "tfa_twin_plus_303049", "thermopro_tp11", "thermopro_tp12", "thermopro_tp211b", "thermopro_tp28b",
        "thermopro_tp828b", "thermopro_tp829b", "thermopro_tp86xb", "thermopro_tx2", "thermopro_tx2c",
        "thermopro_tx7b", "thermor", "thermor_a6n_132tx", "tpms_abarth124", "tpms_airpuxem", "tpms_ave", "tpms_bmw",
        "tpms_bmwg3"]


def test_all_devices_registered_with_protocol_numbers():
    devs = {d.key: d for d in registry.all_templates()}
    for k in KEYS:
        assert k in devs, k
        assert devs[k].protocol_num > 0, k
    # flags copied from the C structs
    assert devs["smoke_gs558"].disabled == 1 and devs["thermopro_tx2"].disabled == 1
    assert devs["thermopro_tx2c"].disabled == 1
    assert devs["solight_te44"].priority == 5 and devs["springfield"].priority == 10
    assert devs["thermopro_tp828b"].priority == 10


# ------------------------------------------------------------------------------------------------ unit tests
def test_silvercrest():
    # second row: 7c 26 <cmd> <check>, 33 bits; cmd_lu_tab[2] = 0
    ev = one("silvercrest", "{8}00{33}7c2602008000", model="Silvercrest-Remote", button=2)
    assert list(ev) == ["model", "button"]
    assert run("silvercrest", "{8}00{33}7c2602018000") == []       # wrong button check -> ABORT_EARLY


def test_simplisafe_gen3_examples():
    # the same packet seen with two different bit alignments (examples of the C comment)
    for code in ("55555554985a8ef0b01004fa89af407800c32b888bff61098d3627bdd5d369ca1800000000",
                 "d55555552616a3bc2c04013ea26bd01e0030cae222ffd842634d89ef7574da728600000000"):
        ev = one("simplisafe_gen3", "{%d}%s" % (len(code) * 4, code), model="SimpliSafe-Gen3", msg_type=2,
                 ctr=4072, encr="7fec2131a6c4f7baba6d", mic="CRC")
        assert list(ev) == ["model", "id", "msg_type", "ctr", "cmac", "encr", "mic"]
    # a flipped payload bit must fail the CRC
    code = "55555554985a8ef0b01004fa89af407800c32b888bff61098d3627bdd5d369ca1800000000".replace("c32b", "c32a")
    assert run("simplisafe_gen3", "{%d}%s" % (len(code) * 4, code)) == []


def test_tfa_14_1504_v2_example():
    # "20 C = 28a0ffce69", preamble tail {24}aaaa5c
    code = "{72}aaaa5c28a0ffce6900"
    one("tfa_14_1504_v2", code, model="TFA-141504v2", battery_ok=1, probe_fail=0, temperature_C=20.0, mic="CRC")
    # "No probe = 2700ffb791"
    ev = one("tfa_14_1504_v2", "{72}aaaa5c2700ffb79100", probe_fail=1)
    assert "temperature_C" not in ev
    # "24 C = 28b0ff6438"
    one("tfa_14_1504_v2", "{72}aaaa5c28b0ff643800", temperature_C=24.0)


def test_thermopro_tp11_example():
    code = "{33}db4157c280{33}db4157c280{33}db4157c280{32}db4157c2"
    one("thermopro_tp11", code, model="Thermopro-TP11", id=0xdb4, temperature_C=14.3, mic="CRC")


def test_thermopro_tp12_example():
    rows = "".join("{41}387321bb8180" for _ in range(16)) + "{40}387321bb81"
    one("thermopro_tp12", rows, model="Thermopro-TP12", id=0x38, temperature_1_C=42.7, temperature_2_C=24.3)


def test_thermopro_tx2c_example():
    rows = "{7}00" + "".join("{45}9500ffe0a000" for _ in range(7)) + "{36}9500ffe0a0"
    ev = one("thermopro_tx2c", rows, model="Thermopro-TX2C", id=0x50, channel=1, battery_ok=1, temperature_C=-0.2,
             button=0)
    assert "humidity" not in ev            # 0x0a means "no humidity sensor"


def test_thermopro_tp211b_samples():
    tail = "d2d2d2d2d20000"
    one("thermopro_tp211b", "{%d}552dd4011ed6036caa14ff%s" % ((3 + 8 + 7) * 8, tail), model="ThermoPro-TP211B",
        id=0x011ed6, battery_ok=1, temperature_C=37.6, mic="CHECKSUM")
    one("thermopro_tp211b", "{%d}552dd4011ed602faaac41e%s" % ((3 + 8 + 7) * 8, tail), temperature_C=26.2)


def test_thermopro_tp28b_example():
    # {259}2802 0626 0000 2802 1107 0000 a290 6d70 a702 000000000000 aaaa 0000000000000 (after the preamble d2aa2dd4)
    body = "28020626000028021107" "0000a2906d70a702" "000000000000" "aaaa" "0000000000000"
    bits = hex_bits("d2aa2dd4" + body)
    bits += "0" * (259 - len(bits)) if len(bits) < 259 else ""
    one("thermopro_tp28b", row_from_bits(bits), model="ThermoPro-TP28b", id=28016, temperature_1_C=22.8,
        alarm_high_1_C=260.6, alarm_low_1_C=0.0, temperature_2_C=22.8, alarm_high_2_C=71.1, flags=41616,
        mic="CHECKSUM")
    # second example: {259}2217 0626 0000 3102 1107 0000 a290 6d70 bf02 ... [Temp1: 172 C, Temp2: 23 C]
    body = "22170626000031021107" "0000a2906d70bf02" "000000000000aaaa0000000000000"
    one("thermopro_tp28b", row_from_bits(hex_bits("d2aa2dd4" + body)), temperature_1_C=172.2, temperature_2_C=23.1)


def test_thermopro_tp82xb_codes():
    # codes of the flex decoder (preamble 552dd4 removed)
    one("thermopro_tp828b", "{188}552dd4772c2eceaa4f3eddeaa4d7b2d2d2d2d2d20000000", model="ThermoPro-TP828b", id=0x77)
    ev = one("thermopro_tp829b", "{188}552dd4082f2efeddeddedde8d2d2d2d2d20000000000000", model="ThermoPro-TP829b",
             id=0x08)
    assert "temperature_1_C" in ev and ev["mic"] == "CHECKSUM"


def test_thermopro_tx7b_codes():
    one("thermopro_tx7b", "{148}552dd4e800293017aa55aa83d2d2d2d2d200", model="ThermoPro-TX7B", id=0xe8,
        temperature_C=25.9, humidity=23, channel=1, battery_ok=1)
    one("thermopro_tx7b", "{148}552dd425202ca00daa55aabbd2d2d2d2d200", id=0x25, humidity=13)


def test_thermor_a6n_132tx_sample():
    rows = "{32}3c017f3c" * 5
    one("thermor_a6n_132tx", rows, model="Thermor-A6N132TX", id=3, channel=3, temperature_C=38.3, mic="CHECKSUM")
    one("thermor_a6n_132tx", "{32}4c017f0c" * 5, id=4, temperature_C=38.3)        # ID=4 sample
    one("thermor_a6n_132tx", "{32}50010cbd" * 5, id=5, temperature_C=26.8)
    assert run("thermor_a6n_132tx", "{32}3c017f3d" * 5) == []                      # bad checksum


def test_thermor_dg950_code():
    # flex rows of the C comment: {9}0c0 {9}758 {9}7f8 {9}358 {9}1f0 {9}1f0 {9}4b8 {9}7f8 {9}258 {9}1e8 ...
    rows = "".join("{9}%s" % r for r in "0c0 758 7f8 358 1f0 1f0 4b8 7f8 258 1e8 3f8 0f8 0f8".split())
    ev = run("thermor", rows)
    assert len(ev) == 1 and ev[0]["model"] == "Thermor-DG950" and ev[0]["mic"] == "CHECKSUM"
    assert ev[0]["id"] == 231 and rnd(ev[0]["temperature_C"]) == 20.9 and ev[0]["wind_dir_deg"] == 202
    assert ev[0]["pairing"] == 0 and ev[0]["rain_rate_mm_h"] == 0.0
    assert run("thermor", "{9}0c0") == []                                          # needs 13 rows


def test_tfa_30_390x_codes():
    codes = [
        ("{272}4b2dd42b1ea051fc6c220c00d90022010500d90022011900d7002c010d00cb27fa60", "TFA-303908", 21.7),
        ("{272}4b2dd42b1ea3b02f72723419e800f4003f00e200f0002800e000e600b800b5abcc2c", "TFA-303902", 23.2),
        ("{320}4b2dd42b24a4903b64105e5fcf006801c6003c00cf006801c6003c00cf006801c6003c006bf5483c", "TFA-303905", 20.7),
        ("{224}4b2dd42b18a529d739420200e3000800e3003700d9000200857b7d7b", "TFA-303901", 22.7),
        ("{272}4b2dd42b1ea651fc6c020c006400c20100006500c30100006600c4010000892210ee", "TFA-303906", 10.0),
    ]
    for code, model, temp in codes:
        ev = one("tfa_30_390x", code, model=model, temperature_C=temp, mic="CRC")
        assert len(ev["temperature_C_last"]) == 3
    corrupt = codes[0][0][:-2] + "61"
    assert run("tfa_30_390x", corrupt) == []


def test_somfy_rts_codes():
    codes = ["{179}f0f0f0f0f0f0f0fe696a965a966a9996a95aaa695a5a0", "{180}f0f0f0f0f0f0f0fe6999969996a9a6a99665955665650",
             "{180}f0f0f0f0f0f0f0fe6996969a96aaa6a99665955665650", "{180}f0f0f0f0f0f0f0fe695a969696a6a6a99665955665650"]
    expected = [("Down (8)", 1086), ("Stop (5)", 1088), ("Up (6)", 1089), ("Prog (12)", 1091)]
    for code, (control, counter) in zip(codes, expected):
        one("somfy_rts", code, model="Somfy-RTS", id=12916042, control=control, counter=counter, retransmission=1,
            mic="CHECKSUM")


def test_somfy_iohc_example():
    # ff33 f6 2000003f dacdea00 016100000000 0bdd fd8ef56f15ad aa1e  (UART encoded, preamble 55..55 + sync ff33)
    msg = bytes.fromhex("f62000003fdacdea00" "016100000000" "0bddfd8ef56f15adaa1e")
    bits = "01" * 12 + uart_encode(bytes.fromhex("ff33")) + uart_encode(msg) + "1" * 8
    one("somfy_iohc", row_from_bits(bits), model="Somfy-IOHC", id=0xdacdea, dst_id=0x00003f, msg_type=0,
        msg="016100000000", mode="One-way", counter=0x0bdd, mac="fd8ef56f15ad", flag_end=1, flag_start=1,
        flag_lpm=1, mic="CRC")
    bad = bytearray(msg)
    bad[-1] ^= 1
    bits = "01" * 12 + uart_encode(bytes.fromhex("ff33")) + uart_encode(bytes(bad)) + "1" * 8
    assert run("somfy_iohc", row_from_bits(bits)) == []


def test_smoke_gs558_synthetic():
    # needs >= 3 rows; 24 bit code, inverted + bit reversed in the packet, repeated rows with the stop pulse
    unit, id_ = 5, 0x1234
    b0 = ((id_ & 7) << 5) | unit
    b1 = (id_ >> 3) & 0xff
    b2 = 0x30 | (id_ >> 11)
    raw = bytes(int(format(v, "08b")[::-1], 2) ^ 0xff for v in (b0, b1, b2))
    rows = "".join("{24}%s" % raw.hex() for _ in range(4))
    ev = run("smoke_gs558", rows)
    assert len(ev) == 1 and ev[0]["model"] == "Smoke-GS558" and ev[0]["id"] == id_ and ev[0]["unit"] == unit
    assert ev[0]["learn"] == 0 and ev[0]["code"] == "%02x%02x%02x" % (b2, b1, b0)
    assert run("smoke_gs558", "{24}ffffff{24}ffffff") == []                        # < 3 rows


def test_steelmate_rejects_noise():
    assert run("steelmate", "{72}0123456789abcdef01") == []


def test_tpms_abarth_rejects_short():
    assert run("tpms_abarth124", "{64}aaaaaaaaaaaaaaaa") == []


# ------------------------------------------------------------------------------------------------ real captures
needs_data = pytest.mark.skipif(not harness.available(), reason="rtl_433_tests not available (RTL433_TESTS)")

# directory -> devices to run (None = the default set); disabled / shadowed devices are selected explicitly
CAPTURE_DIRS = {
    "silvercrest": None, "simplisafe": None, "smoke_gs558": ["smoke_gs558"], "solight_te44": ["solight_te44"],
    "somfy": None, "springfield": None, "steelmate-TPMS": None, "telldus": None, "tfa_14_1504_v2": None,
    "tfa_30_3211_02": None, "TFA-303307": None, "TFA-Drop-30.3233.01": None, "TFA-Marbella-30.3238.06": None,
    "TFA_Marbella": None, "TFA-Pool-thermometer-30.3160": None, "TFA-Twin-Plus-30.3049": None,
    "TFA_30.3196_TempHumid": None, "thermopro-211b": None, "thermopro-tp11": None, "thermopro-tp12": None,
    "thermopro-tp86xb": None, "thermopro-tx2": ["thermopro_tx2"], "thermopro-tx2c": ["thermopro_tx2c"],
    "thermopro-tx7b": None, "thermopro_tp28b": None, "Thermor DG950": None, "thermor-A6N-132TX": None,
    "abarth124_tpms": None, "shenzhen-egq_q85_tpms": None,
}


@needs_data
@pytest.mark.parametrize("dirname", sorted(CAPTURE_DIRS))
def test_captures(dirname):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    caps = harness.find_captures([dirname])
    if os.environ.get("RTL433_FULL") != "1":
        n = 1 if dirname == "TFA-303307" else 2
        caps = caps[:: max(1, len(caps) // n)][:n]
    keys = CAPTURE_DIRS[dirname]
    results = [harness.run_capture(p, devices=get_devices(keys=keys) if keys else None) for p in caps]
    s = harness.summarize(results)
    assert s["expected"] > 0, s
    assert s["strict"] == s["expected"], [str(r.path) for r in results if r.strict != len(r.expected)]


@needs_data
@pytest.mark.parametrize("dirname", ["BMW_G4_TPMS", "BMW_G5_TPMS"])
def test_bmw_gen5_cs16_captures(dirname):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    root = harness.tests_root() / "tests" / dirname
    for p in sorted(root.glob("*.cs16"))[:1]:
        x = np.fromfile(p, dtype="<i2").astype(np.float64)
        u = (x / np.abs(x).max() * 127 + 128).round().clip(0, 255).astype(np.uint8)   # cs16 -> cu8, full scale
        from websdr.apps.ism.rtl433 import decode_iq
        got = decode_iq(u.tobytes(), 2_500_000, 433.92e6)
        exp = harness.load_expected(p)
        s, _l, _m, _extra = harness.compare(exp, got)
        assert exp and s == len(exp), (exp, got)


# ------------------------------------------------------------------------------------------ synthetic frames
def test_srsmith_pool_srs_2c_tx_synthetic():
    from websdr.apps.ism.rtl433.bit_util import crc8, crc16, reverse8
    pin = 0b0101                                          # bits sent inverted and reversed in the bottom nibble
    pin_container = (~reverse8(pin << 4)) & 0xFF
    b = bytearray([0x07, 0x01, 0xff, 0xff, 0xf5, pin_container, 0x0d, 0])
    b[7] = crc8(b[1:], 6, 1, 1)
    crc = crc16(b, 8, 0x8005, 0xFFFF)
    frame = bytes.fromhex("aad391d391") + bytes(b) + bytes([crc >> 8, crc & 0xFF])
    ev = one("srsmith_pool_srs_2c_tx", "{%d}%s" % (len(frame) * 8, frame.hex()), model="SRSmith-SRS2CTX",
             button_press=0x0d, button_press_name="On/Off Channel 1", unknown=0x01fffff5, mic="CRC")
    assert ev["id"] == (pin << 4)
    frame = frame[:-1] + bytes([frame[-1] ^ 1])
    assert run("srsmith_pool_srs_2c_tx", "{%d}%s" % (len(frame) * 8, frame.hex())) == []


def test_tpms_airpuxem_synthetic():
    from websdr.apps.ism.rtl433.bit_util import crc8
    payload = bytes.fromhex("0123abcd") + bytes([0x95, 0x00, 25, 150])     # id, flags/pressure, temp, battery
    crc = crc8(payload, 8, 0x2f, 0xaa)
    bits = "0101" + "".join(format(v, "08b") for v in payload) + format(crc, "08b") * 2
    mc = "".join("01" if c == "1" else "10" for c in bits)
    raw = "".join("1" if c == "0" else "0" for c in hex_bits("aaaaa9") + mc)   # the decoder inverts the row first
    ev = one("tpms_airpuxem", row_from_bits(raw + "0" * 8), model="Airpuxem-TYH11EU6ZQ", type="TPMS", id="0123abcd",
             temperature_C=25.0, battery_V=3.0, mic="CRC")
    assert ev["position"] == 5 and ev["flags"] == 1 and ev["pressure_kPa"] == 156.0
