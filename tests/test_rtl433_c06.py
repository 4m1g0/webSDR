"""Tests of the rtl_433 devices ported in chunk c06 (ht680 ... m_bus): unit vectors from the comments of the C sources
and from rtl_433_tests, plus a spread sample of the real captures (skipped when rtl_433_tests is not available, see
``tests/rtl433_harness.py``; ``RTL433_FULL=1`` runs every capture)."""
import json
import os
from pathlib import Path

import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import BitBuffer, get_devices, registry
from websdr.apps.ism.rtl433.devices import m_bus
from websdr.apps.ism.rtl433.registry import Device
from websdr.apps.ism.rtl433.constants import FSK_PULSE_PCM

registry.STRICT = True

MODULES = ["ht680", "ibis_beacon", "ido", "ikea_sparsnas", "infactory", "inkbird_ith20r", "inovalley-kw9015b",
           "insteon", "interlogix", "intertechno", "jasco", "kedsum", "kerui", "kidde_smoke", "kinggates",
           "klimalogg", "lacrosse_breezepro", "lacrosse_r1", "lacrosse_th3", "lacrosse_tx141x", "lacrosse_tx22uit",
           "lacrosse_tx31u", "lacrosse_tx34", "lacrosse_tx35", "lacrosse_wr1", "lacrosse_ws6868", "lacrosse_ws7000",
           "lacrossews", "lightwave_rf", "m_bus"]


def _keys():
    from websdr.apps.ism.rtl433.registry import all_templates
    return sorted(t.key for t in all_templates() if t.module.split(".")[-1] in MODULES)


KEYS = _keys()


def _decode(key, code):
    dev = get_devices(keys=[key])[0]
    n = dev.account(BitBuffer.from_code(code))
    return n, dev.events


def test_all_devices_registered():
    assert len(KEYS) == 38
    for k in ("ht680", "ikea_sparsnas", "insteon", "m_bus_mode_c_t", "m_bus_mode_c_t_downlink", "m_bus_mode_s",
              "m_bus_mode_r", "m_bus_mode_f", "radian", "lacrosse_tx22uit_ook", "lacrosse_ws6868_tx232th"):
        assert k in KEYS
    # a few parameters copied from the r_device structs
    t = {d.key: d for d in get_devices(keys=KEYS)}
    assert t["lacrosse_tx141x"].sync_width == 833 and t["lacrosse_tx141x"].gap_limit == 625
    assert t["kw9015b"].disabled == 1 and t["ido"].tolerance == 300
    assert t["m_bus_mode_s"].short_width == pytest.approx(1000 / 32.768)
    assert t["m_bus_mode_r"].short_width == pytest.approx(1000 / 4.8 / 2, rel=1e-6)


# ------------------------------------------------------------------------------------------------ comment vectors
def test_tx22uit_comment_vectors():
    n, ev = _decode("lacrosse_tx22uit", "{152}aaaa2dd4a2a505721058200038004000fc0000")
    assert n == 1
    e = ev[0]
    assert e["model"] == "LaCrosse-TX22UIT" and e["id"] == 0xa2 and e["flags"] == 0xa5
    assert e["temperature_C"] == pytest.approx(17.2, abs=1e-4) and e["humidity"] == 58
    assert e["rain_mm"] == 0.0 and e["wind_avg_km_h"] == 0.0 and e["wind_dir_deg"] == 180 and e["wind_gust_km_h"] == 0.0
    n, ev = _decode("lacrosse_tx22uit", "{104}aaaa2dd4a28204892" "01c700000")
    assert ev[0]["temperature_C"] == pytest.approx(8.9, abs=1e-4) and ev[0]["rain_mm"] == pytest.approx(14.504)
    # a corrupted CRC is rejected
    n, ev = _decode("lacrosse_tx22uit", "{104}aaaa2dd4a28204882" "01c700000")
    assert n == 0 and not ev


def test_tx35_and_tx29_share_the_frame():
    n, ev = _decode("lacrosse_tx35", "{64}aa2dd49284486aec")
    assert ev[0]["model"] == "LaCrosse-TX35DTHIT" and ev[0]["id"] == 10 and ev[0]["temperature_C"] == pytest.approx(4.8, abs=1e-4)
    assert "humidity" not in ev[0]         # 0x6a: no humidity sensor
    n, ev = _decode("lacrosse_tx29", "{64}aa2dd49284486aec")
    assert ev[0]["model"] == "LaCrosse-TX29IT"


def test_infactory_example():
    n, ev = _decode("infactory", "{40}0f305ce761")             # example payload of the C comment
    e = ev[0]
    assert e["model"] == "inFactory-TH" and e["id"] == 15 and e["channel"] == 1 and e["humidity"] == 76
    assert e["temperature_F"] == pytest.approx(58.6, abs=1e-3) and e["mic"] == "CRC"
    n, ev = _decode("infactory", "{40}0f305ce762")             # bad CRC/channel
    assert n == 0


def test_ikea_sparsnas_example_and_cached_state():
    # example packet of the C comment behind the 0xAAAAD201 preamble/sync; the sender id is found by brute force
    code = "{192}aaaad20111a15f070ea2dfefe6d5fdd20547e6340ae7be61"
    dev = get_devices(keys=["ikea_sparsnas"])[0]
    assert dev.account(BitBuffer.from_code(code)) == 1
    e = dev.events[0]
    assert e["id"] == 617633 and e["pulses_per_kWh"] == 1000 and e["effect"] == 1158 and e["pulses"] == 3577564
    assert e["cumulative_kWh"] == pytest.approx(3577.564, abs=1e-2) and e["battery_ok"] == pytest.approx(1.0)
    assert dev.decode_ctx["sensor_id"] == 617633                   # the C static variable lives in decode_ctx
    dev.events.clear()
    assert dev.account(BitBuffer.from_code(code)) == 1 and dev.events[0]["id"] == 617633


def test_radian_issue_3408_vector():
    d = Path(harness.tests_root()) / "tests" / "radian"
    code = [l.strip() for l in (d / "codes_test.txt").read_text().splitlines() if l.strip() and not l.startswith("#")][0] \
        if (d / "codes_test.txt").exists() else None
    if code is None:
        pytest.skip("rtl_433_tests/tests/radian not fetched")
    exp = json.loads((d / "codes_test.json").read_text())
    n, ev = _decode("radian", code)
    assert n == 1 and ev[0] == {k: v for k, v in exp.items() if k != "time"}


# --------------------------------------------------------------------------------------- constructed frames
def _manchester(bits):
    return "".join("01" if b == "1" else "10" for b in bits)


def test_jasco_manchester_frame():
    b0, b1, b2 = 0x12, 0x34, 0xef
    pkt = [b0, b1, b2, b0 ^ b1 ^ b2]
    bits = "1111110000001100" + _manchester("".join(format(x, "08b") for x in pkt))     # 0xfc0c preamble + 32 bits
    n, ev = _decode("jasco", "{%d}%s" % (len(bits), format(int(bits, 2), "0%dx" % (len(bits) // 4))))
    assert n == 1 and ev[0] == {"model": "Jasco-Security", "id": 0x1234, "status": 1, "mic": "CHECKSUM"}
    pkt[3] ^= 1
    bits = "1111110000001100" + _manchester("".join(format(x, "08b") for x in pkt))
    n, ev = _decode("jasco", "{%d}%s" % (len(bits), format(int(bits, 2), "0%dx" % (len(bits) // 4))))
    assert n == 0


def _code(*rows):
    """BitBuffer code of rows given as bit strings."""
    return "".join("{%d}%s" % (len(r), format(int(r + "0" * (-len(r) % 4), 2), "0%dx" % ((len(r) + 3) // 4)))
                   for r in rows)


def test_kerui_nine_repeats():
    # 24 bit data (inverted: short pulse is 0) plus the sync bit as 25th bit: id 0x12345, command 0xe = open
    row = format((~0x12345E) & 0xFFFFFF, "024b") + "0"
    n, ev = _decode("kerui", _code(*[row] * 9))
    assert n == 1 and ev[0]["id"] == 0x12345 and ev[0]["cmd"] == 0xe and ev[0]["opened"] == 1 and ev[0]["state"] == "open"
    assert list(ev[0])[:4] == ["model", "id", "cmd", "opened"]
    n, ev = _decode("kerui", _code(*[row] * 8))          # less than 9 repeats: rejected
    assert n == 0


def test_ht680_tristate_remote():
    # 5 sync bits (10101xxx) then 36 bits; the fixed "open" tristate bits are A4/A5, AD10, AD13, AD16/AD17
    b = [0x12, 0xa3, 0x48, 0x2a, 0xa0]
    bits = "10101" + "".join(format(x, "08b") for x in b)[:36]
    n, ev = _decode("ht680", _code(bits))
    assert n == 1 and ev[0]["model"] == "HT680-Remote" and ev[0]["id"] == (b[0] << 12 | b[1] << 4 | b[2] >> 4)
    assert len(ev[0]["tristate"]) == 18


# ------------------------------------------------------------------------------------------------- m_bus helpers
def test_m_bus_helpers():
    assert m_bus.bcd2int(0x42) == 42
    assert m_bus.m_bus_manuf_decode((ord("D") - 64) << 10 | (ord("M") - 64) << 5 | (ord("E") - 64)) == "DME"
    assert m_bus.m_bus_device_type_str(0x07) == "Water" and m_bus.m_bus_device_type_str(0x77) == ""
    assert [m_bus.m_bus_decode_3of6(x) for x in (22, 13, 41, 0)] == [0x0, 0x1, 0xF, 0xF0]
    # value codings: 16 bit signed, 24 bit sign extended, 8 digit BCD, 32 bit float rounded
    assert m_bus.m_bus_decode_val(bytes([0xfe, 0xff]), 0, 2) == (2, -2)
    assert m_bus.m_bus_decode_val(bytes([0x00, 0x00, 0x80]), 0, 3) == (3, -8388608)
    assert m_bus.m_bus_decode_val(bytes([0x78, 0x56, 0x34, 0x12]), 0, 12) == (4, 12345678)
    assert m_bus.m_bus_decode_val(bytes([0x00, 0x00, 0x20, 0x41]), 0, 5) == (4, 10)         # 10.0f
    assert m_bus.m_bus_decode_val(bytes([0x05]) + bytes(8), 0, 13) == (6, 0)                # LVAR string of 5 chars
    assert m_bus.m_bus_decode_val(bytes(1), 0, 15)[0] == -1
    # time point formats
    assert m_bus.m_bus_tm_decode(bytes([0x10, 0x35, 0x30, 0x3b]), 0, 4)[0] == "25-11-16T21:16:00"
    assert m_bus.m_bus_tm_decode(bytes([0x00, 0x00]), 0, 3)[0] == "unknown"
    # numbers are scaled like append_val: 12345 * 10^-3 Wh -> 12.345 Wh, exponent 3 -> kWh prefix
    d = m_bus.append_val({}, m_bus.kEnergy_Wh, 0, 0, "", "", 12345, -3)
    assert d == {"inst_energy_wh_0": "12.345 Wh"}
    d = m_bus.append_val({}, m_bus.kVolume, 1, 2, "", "", 7, 1 - 6 + 6)
    assert list(d) == ["max_volume_2"]


def test_m_bus_format_a_telegram_and_encrypted_ell():
    """A synthetic mode C format A telegram (CRC-16 0x3D65 per block): unencrypted CI 0x7a with an energy record."""
    from websdr.apps.ism.rtl433.bit_util import crc16

    def with_crc(b):
        c = ~crc16(bytes(b), len(b), 0x3D65, 0) & 0xFFFF
        return bytes(b) + bytes([c >> 8, c & 0xFF])

    # L=C+M(2)+ID(4)+ver+type+CI+AC+ST+CW(2)+DIF/VIF+value(4 BCD) = 9 + 5 + 2 + 4 = 20 for DIF 0C VIF 03 (Wh * 1)
    payload = bytes([0x7a, 0x11, 0x00, 0x00, 0x00, 0x0c, 0x03, 0x78, 0x56, 0x34, 0x12])
    head = bytes([len(payload) + 9, 0x44, 0xa5, 0x11, 0x29, 0x01, 0x85, 0x84, 0x76, 0x07])
    blocks = with_crc(head) + with_crc(payload[:16]) + (with_crc(payload[16:]) if len(payload) > 16 else b"")
    bits = "".join(format(x, "08b") for x in (bytes([0x54, 0x3D, 0x54, 0xCD]) + blocks))
    bits = "0" * 16 + bits
    code = "{%d}%s" % (len(bits), format(int(bits, 2), "0%dx" % (len(bits) // 4)))
    n, ev = _decode("m_bus_mode_c_t", code)
    assert n == 1
    e = ev[0]
    assert e["model"] == "Wireless-MBus" and e["mode"] == "C" and e["M"] == "DME" and e["id"] == 84850129
    assert e["type_string"] == "Water" and e["CI"] == 0x7a and e["mic"] == "CRC"
    assert e["inst_energy_wh_0"] == "12345678.000 Wh" and "payload_encrypted" not in e


# ------------------------------------------------------------------------------------------ real captures
DIRS = ["HT680_remote", "IBIS_beacon", "ido", "IKEA_Sparsnas", "infactory_PV-8796-675", "inkbird",
        "inovalley-kw9015b", "insteon", "interlogix", "intertechno", "kedsum", "Kerui-D026", "KIDDE_RF-SM-DC",
        "kinggates", "knx_rf", "lacrosse", "lacrosse_ltv", "lacrosse_ws6868", "lacrosse_ws7000",
        "lightwave-mood-switch", "lightwave-socket", "m_bus", "TFA-KlimaLogg-30.3180.IT"]
needs_data = pytest.mark.skipif(not harness.available(), reason="rtl_433_tests not available (RTL433_TESTS)")


@needs_data
@pytest.mark.parametrize("dirname", DIRS)
def test_c06_captures(dirname):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    caps = harness.find_captures([dirname])
    if os.environ.get("RTL433_FULL") != "1":
        caps = caps[:: max(1, len(caps) // 3)]                      # a few captures of every directory
    results = []
    for p in caps:
        results.append(harness.run_capture(p, devices=get_devices(keys=KEYS)))
    s = harness.summarize(results)
    # strict: every expected event of one of the ported models is decoded with the same keys and values
    assert s["strict"] == s["expected"], [(str(r.path)[-60:], len(r.expected), r.strict) for r in results
                                           if r.strict < len(r.expected)]
