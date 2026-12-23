"""Tests of the rtl_433 devices ported in chunk c01 (abmt ... brennenstuhl_rcs_2044 and the whole of acurite.py).

Unit vectors come from the comments of the C sources and from the ``codes_test.txt`` files of rtl_433_tests; the capture
tests validate against the real rtl_433_tests captures and skip when the data is missing (see tests/rtl433_harness.py).
"""
import os

import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import BitBuffer, get_devices, registry
from websdr.apps.ism.rtl433 import bit_util as bu
from websdr.apps.ism.rtl433.constants import DECODE_FAIL_MIC

registry.STRICT = True


def run(key, code):
    """Decode a bit buffer code with one device; returns (return value, events)."""
    dev = get_devices(keys=[key])[0]
    n = dev.account(BitBuffer.from_code(code))
    return n, dev.events


def hexbits(hexstr):
    return "{%d}%s" % (len(hexstr) * 4, hexstr)


# ------------------------------------------------------------------------------------------------------ registration
def test_all_devices_registered():
    keys = {d.key for d in get_devices(disabled=3)}
    for k in ["abmt", "acurite_01185m", "akhan_100F14", "alectov1", "alps_fwb1u545_car_remote",
              "ambientweather_tx8300", "ambientweather_wh31e", "ant_antplus", "apator_metra_eitn30",
              "apator_metra_erm30", "arad_ms_meter", "archos_tbh", "arexx_ml", "astrostart_2000", "atech_ws308",
              "audiovox_pro_oe3b", "auriol_4ld5661", "auriol_aft77b2", "auriol_afw2a1", "auriol_ahfl",
              "auriol_hg02832", "auriol_hg04641a", "badger_orion", "orion_endpoint", "orion_endpoint_2020",
              "baldr_hcs528arf", "baldr_rain", "baldr_therm", "baylan_um1", "blueline", "blyss", "bm5",
              "brennenstuhl_rcs_2044", "acurite_rain_896", "acurite_th", "acurite_txr", "acurite_986",
              "acurite_985", "acurite_606", "acurite_590tx", "acurite_00275rm"]:
        assert k in keys, k
    # default enabled set follows the C ``disabled`` flags
    enabled = {d.key for d in get_devices()}
    for k in ["akhan_100F14", "ant_antplus", "auriol_4ld5661", "baldr_rain", "brennenstuhl_rcs_2044"]:
        assert k in keys and k not in enabled, k


# ------------------------------------------------------------------------------------------------------ acurite
def _acurite_row(b):
    """Acurite txr rows are sent inverted: build the {n}hex code of the on-air bits."""
    return hexbits(bytes(x ^ 0xFF for x in b).hex())


def _with_parity(b):
    out = bytearray(b)
    for i in range(2, len(out) - 1):
        out[i] = (out[i] & 0x7F) | (0x80 if bu.parity8(out[i] & 0x7F) else 0)
    out[-1] = bu.add_bytes(out, len(out) - 1) & 0xFF
    return out


def test_acurite_tower_and_1190():
    # 592TXR tower: channel A (0xC0), id 0x0123, battery ok, humidity 55 %, temperature 21.5 C (raw 1215)
    b = _with_parity(bytes([0xC1, 0x23, 0x44, 55, 1215 >> 7, 1215 & 0x7F, 0]))
    n, ev = run("acurite_txr", _acurite_row(b))
    assert n == 1
    assert ev[0] == {"model": "Acurite-Tower", "id": 0x0123, "channel": "A", "battery_ok": 1,
                     "temperature_C": pytest.approx(21.5, abs=1e-4), "humidity": 55, "mic": "CHECKSUM"}
    # 1190 leak detector, wet
    b = _with_parity(bytes([0x81, 0x23, 0x41, 0x10, 0x00, 0x00, 0]))
    n, ev = run("acurite_txr", _acurite_row(b))
    assert n == 1 and ev[0]["model"] == "Acurite-Leak" and ev[0]["leak_detected"] == 1 and ev[0]["channel"] == "B"
    # a bad checksum is rejected
    b[-1] ^= 1
    n, ev = run("acurite_txr", _acurite_row(b))
    assert n == 0 and not ev


def test_acurite_txr_other_message_types():
    # 6045M lightning detector (type 0x2f, 9 bytes): 20.0 C -> raw 1480 + 111 = 1591 F*10 offset, 40 % humidity
    traw = int(68.0 * 10 + 1480)  # 68 F
    b = _with_parity(bytes([0xC1, 0x23, 0x6F, 40, (traw >> 7) & 0x1F | 0x40, traw & 0x7F, 0x05, 0x40 | 0x05, 0]))
    n, ev = run("acurite_txr", _acurite_row(b))
    assert n == 1 and ev[0]["model"] == "Acurite-6045M"
    assert ev[0]["temperature_F"] == pytest.approx(68.0, abs=1e-3) and ev[0]["humidity"] == 40
    assert ev[0]["storm_dist"] == 5 and ev[0]["active"] == 1 and ev[0]["strike_count"] == 0x0b
    # 515 freezer (type 0x09, 6 bytes): 10.0 F
    traw = int(10.0 * 10 + 1480)
    b = _with_parity(bytes([0xC1, 0x23, 0x49, traw >> 7, traw & 0x7F, 0]))
    n, ev = run("acurite_txr", _acurite_row(b))
    assert n == 1 and ev[0]["model"] == "Acurite-515" and ev[0]["channel"] == "AF"
    assert ev[0]["temperature_F"] == pytest.approx(10.0, abs=1e-3)
    # 899 rain gauge (type 0x30, 8 bytes): 100 tips -> 25.4 mm
    b = _with_parity(bytes([0xC1, 0x23, 0x70, 0, 0, 0, 100, 0]))
    n, ev = run("acurite_txr", _acurite_row(b))
    assert n == 1 and ev[0]["model"] == "Acurite-Rain899" and ev[0]["rain_mm"] == pytest.approx(25.4, abs=1e-3)
    # 5n1 wind/rain (type 0x31, 8 bytes)
    b = _with_parity(bytes([0xC1, 0x23, 0x71, 0x00, 0x06, 0x00, 0x0a, 0]))
    n, ev = run("acurite_txr", _acurite_row(b))
    assert n == 1 and ev[0]["model"] == "Acurite-5n1" and ev[0]["wind_dir_deg"] == 0.0
    assert ev[0]["rain_in"] == pytest.approx(0.1, abs=1e-3)
    # Atlas temperature/humidity (type 0x05, 8 bytes): 77 F, 50 %
    traw = int(77.0 * 10 + 400)
    b = _with_parity(bytes([0xC1, 0x23, 0x45, 0x00, (traw >> 7) & 0x0F, traw & 0x7F, 50, 0]))
    n, ev = run("acurite_txr", _acurite_row(b))
    assert n == 1 and ev[0]["model"] == "Acurite-Atlas" and ev[0]["temperature_F"] == pytest.approx(77.0, abs=1e-3)
    assert ev[0]["humidity"] == 50 and ev[0]["message_type"] == 5
    # Optimus temperature/humidity (type 0x3b, 10 bytes)
    traw = int(50.0 * 10 + 400)
    b = _with_parity(bytes([0xC1, 0x23, 0x7B, 0x00, (traw >> 7) & 0x0F, traw & 0x7F, 40, 0, 0, 0]))
    n, ev = run("acurite_txr", _acurite_row(b))
    assert n == 1 and ev[0]["model"] == "Acurite-Optimus" and ev[0]["temperature_F"] == pytest.approx(50.0, abs=1e-3)
    assert ev[0]["wind_avg_km_h"] == 0.0 and ev[0]["raw_msg"].startswith("c123")


def test_acurite_986_985():
    # 986: temperature 70 F (0x46), id 0x1234, status 0 -> sensor 1 refrigerator; sent LSB first
    br = bytearray([0x46, 0x12, 0x34, 0x00, 0])
    br[4] = bu.crc8le(br, 4, 0x07, 0)
    row = bytes(bu.reverse8(x) for x in br)
    n, ev = run("acurite_986", hexbits(row.hex()))
    assert n == 1 and ev[0]["model"] == "Acurite-986" and ev[0]["channel"] == "1R"
    assert ev[0]["temperature_F"] == 70.0 and ev[0]["id"] == 0x1234 and ev[0]["battery_ok"] == 1
    # 985: two sync bytes, -5 F (sign and magnitude 0x85), sensor 2 with low battery (status 0x05)
    br = bytearray([0xAA, 0xAA, 0x85, 0x12, 0x34, 0x05, 0])
    br[6] = bu.crc8le(br[2:], 4, 0x07, 0)
    row = bytes(bu.reverse8(x) for x in br)
    n, ev = run("acurite_985", hexbits(row.hex()))
    assert n == 1 and ev[0]["channel"] == "2F" and ev[0]["temperature_F"] == -5.0 and ev[0]["battery_ok"] == 0


def test_acurite_00275rm_majority_vote():
    b = bytearray([0x12, 0x34, 0x41, 0x56, 0x40, 0x0c, 0x00, 0x00, 0x00, 0x00, 0x00])  # probe 0 (no probe)
    # crc16lsb over 11 bytes must be 0: solve the two CRC bytes (b[9], b[10]) by brute force
    for c in range(65536):
        b[9], b[10] = c & 0xFF, c >> 8
        if bu.crc16lsb(b, 11, 0x00b2, 0x00d0) == 0:
            break
    row = hexbits(bytes(x ^ 0xFF for x in b).hex())
    n, ev = run("acurite_00275rm", row)
    assert n == 1 and ev[0]["model"] == "Acurite-00275rm" and ev[0]["mic"] == "CRC"


# ------------------------------------------------------------------------------------------------------ devices with C example data
def test_arexx_ml_codes_of_rtl_433_tests():
    # codes_test.txt / codes_test.json of rtl_433_tests/tests/arexx_ml (TSN-70E, extended 24 bit id)
    cases = [("{121}2aaaaaaad57c717afe5ffd1b7807fff", 199197, "humidity", 48.806, 1481),
             ("{121}2aaaaaaad57c717afe5ffd1bd728fff", 199197, "humidity", 48.774, 1480),
             ("{138}2aaaaaaad57d3d5b7d0fee7ffd7bbd9cdb7", 18821, "humidity", 49.541, 1504),
             ("{121}2aaaaaaad57c71fafe5ff3b10c73fff", 199196, "temperature_C", 23.010, 6301),
             ("{137}2aaaaaaad57d3ddb73b1b6fffd7bbde25cf", 18820, "temperature_C", 23.000, 6300)]
    for code, id_, key, value, raw in cases:
        n, ev = run("arexx_ml", code)
        assert n == 1, code
        assert ev[0]["id"] == id_ and ev[0]["sensor_raw"] == raw and ev[0]["mic"] == "CRC"
        assert ev[0][key] == pytest.approx(value, abs=1e-3)


def test_auriol_hg04641a_codes_of_rtl_433_tests():
    for code, temp, batt in [("{36}12f4109990", 15.3, 1), ("{36}12f410e490", 22.8, 1), ("{36}12f41f7300", -14.1, 1),
                             ("{36}12f490ec90", None, 0)]:
        n, ev = run("auriol_hg04641a", code + code)
        assert n == 1 and ev[0]["id"] == 4852 and ev[0]["battery_ok"] == batt
        if temp is not None:
            assert ev[0]["temperature_C"] == pytest.approx(temp, abs=1e-3)
    n, ev = run("auriol_hg04641a", "{36}12f410998{36}12f410998")  # bad checksum
    assert n == 0


def test_apator_metra_eitn30_sample():
    # the second sample of the C comment (data after the 0xaaaa699a preamble + sync word); the CRC of the first one
    # printed in the comment is off by one bit
    n, ev = run("apator_metra_eitn30", hexbits("aaaa699a" + "eec25edb8e003d1584cadf3478f9300a82bdf557"))
    assert n == 1
    e = ev[0]
    assert e["model"] == "ApatorMetra-EITN30" and e["len"] == 17 and e["mic"] == "CRC"
    assert e["id"] == 0x39E7E9F9 ^ 0x38000000 and e["current_heating"] == 0x0208 and e["last_yr_heating"] == 0x0A2D
    assert e["date"] == "2026-01-26"
    n, ev = run("apator_metra_eitn30", hexbits("aaaa699a" + "eec25edb8e003d1584cadf3478f9300a82bdf558"))
    assert n == 0


def test_orion_endpoint_sample():
    n, ev = run("orion_endpoint", hexbits("aaaaec62ec62" + "ebe11d9aed5f997ce8719231426214" + "0ab3956ed87d597e"))
    assert n == 1 and ev[0]["model"] == "Orion-Endpoint" and ev[0]["mic"] == "CRC"


def test_ambientweather_wh31e_family():
    def pkt(payload):
        return hexbits("aaaaaaaaaaaa" + "2dd4" + payload)

    n, ev = run("ambientweather_wh31e", pkt("30c381d55c2acf0835442c"))  # WH31E
    assert n == 1 and ev[0]["model"] == "AmbientWeather-WH31E" and ev[0]["id"] == 0xc3 and ev[0]["channel"] == 1
    assert ev[0]["humidity"] == 0x5c and ev[0]["temperature_C"] == pytest.approx(((0x01 << 8 | 0xd5) - 400) * 0.1, abs=1e-3)
    n, ev = run("ambientweather_wh31e", pkt("52274a2010200206550575" + "00000000"))  # radio clock, 2020-10-20 02:06:55
    assert n == 1 and ev[0]["radio_clock"] == "2020-10-20T02:06:55Z"
    n, ev = run("ambientweather_wh31e", pkt("4000cd6f10000064f000027b0000"))  # WH40
    assert n == 1 and ev[0]["model"] == "EcoWitt-WH40" and ev[0]["id"] == 0xcd6f and ev[0]["rain_mm"] == 0.0
    n, ev = run("ambientweather_wh31e", pkt("20002c87980013049e20" + "0000000000"))  # WN20
    assert n == 1 and ev[0]["model"] == "EcoWitt-WN20" and ev[0]["id"] == 0x2c87 and ev[0]["rain_mm"] == pytest.approx(1.9)
    n, ev = run("ambientweather_wh31e", pkt("68000" "0c5" "0000" "4b" "0f" "ffff" "00" "5a" "00" "00" "d0" "af" "104"))  # WS68
    assert n == 1 and ev[0]["model"] == "EcoWitt-WS68" and ev[0]["id"] == 0xc5 and ev[0]["wind_dir_deg"] == 0x5a


def test_auriol_comment_vectors():
    n, ev = run("auriol_aft77b2", "{68}a5cf802017300cac90")
    assert n == 1 and ev[0]["id"] == 0xf8 and ev[0]["temperature_C"] == pytest.approx(17.3)
    n, ev = run("auriol_afw2a1", "".join("{36}9080baa3a0" for _ in range(12)))
    assert n == 1 and ev[0]["id"] == 144 and ev[0]["channel"] == 1 and ev[0]["battery_ok"] == 1
    assert ev[0]["temperature_C"] == pytest.approx(18.6, abs=1e-3) and ev[0]["humidity"] == 58.0
    n, ev = run("auriol_ahfl", "{42}f200ef7c4140{42}f200ef7c4140")
    assert n == 1 and ev[0]["id"] == 242 and ev[0]["temperature_C"] == pytest.approx(23.9, abs=1e-3)
    assert ev[0]["humidity"] == 62 and ev[0]["battery_ok"] == 0
    n, ev = run("auriol_4ld5661", "{52}1a8088f000145")
    assert n == 1 and ev[0]["id"] == 0x1a and ev[0]["temperature_C"] == pytest.approx(13.6, abs=1e-3)
    assert ev[0]["rain"] == 0x145 and ev[0]["battery_ok"] == 1


def test_atech_ws308_comment_vector():
    n, ev = run("atech_ws308", "{9}ff0{71}aaeeaaaabbaabaaaec")
    assert n == 1 and ev[0]["model"] == "Atech-WS308" and ev[0]["id"] == 0x0c
    assert ev[0]["temperature_C"] == pytest.approx(18.4, abs=1e-3)


def test_baldr_comment_vectors():
    n, ev = run("baldr_rain", "{36}75b000027{36}75b000027{36}75b000027")
    assert n == 1 and ev[0]["rain_in"] == pytest.approx(0.039) and ev[0]["id"] == 0x75b
    n, ev = run("baldr_therm", "".join("{64}60811bf2c0000800" for _ in range(8)))
    assert n == 1 and ev[0]["channel"] == 1 and ev[0]["temperature_C"] == pytest.approx(28.3, abs=1e-3)
    assert ev[0]["humidity"] == 44 and ev[0]["battery_ok"] == 1 and ev[0]["startup"] == 1
    n, ev = run("baldr_therm", "".join("{64}9c211af2d0000812" for _ in range(8)))
    assert n == 1 and ev[0]["channel"] == 3 and ev[0]["temperature_C"] == pytest.approx(28.2, abs=1e-3)


def test_baylan_um1_comment_vector():
    n, ev = run("baylan_um1", hexbits("aad391d391" + "47160800916200" + "00f7a2"))
    assert n == 1 and ev[0]["id"] == "00081647" and ev[0]["volume_m3"] == pytest.approx(629.1)
    n, ev = run("baylan_um1", hexbits("aad391d391" + "47160800916200" + "00f7a3"))
    assert n == 0


def test_blueline_decoder_with_id_argument():
    from websdr.apps.ism.rtl433.devices.blueline import blueline_create, rev_crc8
    dev = blueline_create("45364")
    assert dev.decode_ctx.current_sensor_id == 45364
    # rev_crc8 is the inverse of crc8: crc8(msg) == remainder after applying the reverse to the CRC
    msg = bytearray([0x12, 0x34])
    crc = bu.crc8(msg, 2, 0x07, 0x00)
    assert rev_crc8(bytearray([0x00, 0x34]), 2, 0x07, crc) == 0x12
    # an ID message (type 0) is inverted on air: 0xFE header, payload id 0x0c4c... (low 2 bits 0), CRC
    payload = bytearray([0x4C, 0xB1])
    row = bytes([0xFE]) + bytes(payload) + bytes([bu.crc8(payload, 2, 0x07, 0)])
    n = dev.account(BitBuffer.from_code(hexbits(bytes(x ^ 0xFF for x in row).hex())))
    assert n == 1 and dev.events[0]["id"] == 0xB14C
    # "auto" learns the ID from an ID message
    dev = blueline_create("auto")
    assert dev.decode_ctx.searching_for_new_id == 1
    dev.account(BitBuffer.from_code(hexbits(bytes(x ^ 0xFF for x in row).hex())))
    assert dev.decode_ctx.current_sensor_id == 0xB14C and dev.decode_ctx.searching_for_new_id == 0


# ------------------------------------------------------------------------------------------------------ synthetic frames
def test_acurite_01185m_roundtrip():
    b = bytearray([0x5A, 0x0C, 0x0B, 0xB8, 0x0B, 0xB8, 0])  # id, battery ok + channel 12, 2 x 200.0 F
    b[6] = bu.add_bytes(b, 6) & 0xFF
    bu.reflect_bytes(b, 7)
    n, ev = run("acurite_01185m", hexbits(bytes(x ^ 0xFF for x in b).hex()))
    assert n == 1 and ev[0]["id"] == 0x5A and ev[0]["channel"] == 12 and ev[0]["battery_ok"] == 1
    assert ev[0]["temperature_1_F"] == pytest.approx((0x0BB8 - 900) * 0.1, abs=1e-3)


def test_badger_orion_3of6_roundtrip():
    from websdr.apps.ism.rtl433.devices.badger_water import _3OF6
    inv = {v: k for k, v in _3OF6.items()}
    data = bytearray([0x34, 0x12, 0x00, 0x01, 0x10, 0x27, 0x00, 0x02])  # id 0x1234, volume 10000 gal
    crc = ~bu.crc16(data, 8, 0x3D65, 0) & 0xFFFF
    data += bytes([crc >> 8, crc & 0xFF])
    bits = "".join(format(inv[x >> 4], "06b") + format(inv[x & 15], "06b") for x in data)
    bits = "0101010101010101" + format(0x543D, "016b") + bits + "0" * 32
    n, ev = run("badger_orion", "{%d}%0*x" % (len(bits), (len(bits) + 3) // 4, int(bits, 2) << (-len(bits) % 4)))
    assert n == 1 and ev[0]["id"] == 0x1234 and ev[0]["volume_gal"] == 10000 and ev[0]["flags_1"] == 1
    assert ev[0]["flags_2"] == 2


def test_arad_checksum_correction_and_options():
    from websdr.apps.ism.rtl433.devices import arad_ms_meter as am
    b = bytearray([0x4b, 0x47, 0xf7, 0x2e, 0x00, 0x40, 0x5f, 0x25, 0x00, 0x00, 0x0c, 0, 0, 0, 0, 0])
    cs = am.arad_checksum(b)
    b[11:16] = cs.to_bytes(5, "big")
    assert am.arad_checksum(b) == (int.from_bytes(b[11:16], "big"))
    good = bytes(b)
    for flips in ([5], [3, 70], [1, 40, 87]):
        c = bytearray(good)
        for f in flips:
            am.arad_flip_payload_bit(c, f)
        syndrome = int.from_bytes(c[11:16], "big") ^ am.arad_checksum(c)
        assert am.arad_correct_bits(c, syndrome) == len(flips)
        assert bytes(c) == good
    dev = am.arad_ms_meter_create("serials=0x112233;44-115, gear=0.01, units=gallons")
    ctx = dev.decode_ctx
    assert ctx.serials == [(0x112233, -1), (44, 115)] and ctx.user_gear_set and ctx.user_units == am.ARAD_UNIT_USG
    assert am.arad_match_serial(ctx, 0x112233, 7) and am.arad_match_serial(ctx, 44, 115)
    assert not am.arad_match_serial(ctx, 44, 1) and not am.arad_match_serial(ctx, 45, 115)
    assert am.arad_parse_u32("0x10") == 16 and am.arad_parse_u32("010") == 8 and am.arad_parse_u32("12x") is None


def test_ant_antplus_crc_alignment():
    # build a 17 byte ANT+ packet (network key 0xc5a6, id 0x1234) with a valid CRC-16/CCITT-FALSE and a 0xaa preamble
    pkt = bytearray([0xa6, 0xc5, 0x34, 0x12, 0x78, 0x05, 0x0a, 1, 2, 3, 4, 5, 6, 7, 8, 0, 0])
    crc = bu.crc16(pkt, 15, 0x1021, 0xffff)
    pkt[15], pkt[16] = crc >> 8, crc & 0xFF
    n, ev = run("ant_antplus", hexbits("aa" + bytes(pkt).hex() + "0000"))
    assert n == 1 and ev[0]["network"] == "ANT+" and ev[0]["id"] == 0x1234 and ev[0]["payload"] == "01 02 03 04 05 06 07 08"
    pkt[3] ^= 1
    n, ev = run("ant_antplus", hexbits("aa" + bytes(pkt).hex() + "0000"))
    assert n == 0


# ------------------------------------------------------------------------------------------------------ real captures
needs_data = pytest.mark.skipif(not harness.available(), reason="rtl_433_tests not available (RTL433_TESTS)")

#: (directory, extra disabled device keys to enable, number of captures to run (0 = all), arguments)
CAPTURE_DIRS = [
    ("acurite", [], 12),
    ("abmt", [], 0),
    ("akhan_remote", ["akhan_100F14"], 0),
    ("alectov1", [], 0),
    ("alps", [], 0),
    ("arad_ms_meter", [], 0),
    ("astroflex", [], 6),
    ("audiovox", [], 5),
    ("auriol", ["auriol_4ld5661"], 8),
    ("baldr_therm", [], 0),
    ("baylan_um1", [], 0),
    ("blyss", [], 0),
    ("bm5v2", [], 0),
    ("brennstuhl_rcs_2044", ["brennenstuhl_rcs_2044"], 5),
    ("ecowitt", [], 4),
    ("EcoWitt-WH40", [], 0),
    ("EcoWitt-WN20", [], 0),
    ("ambient_weather", [], 6),
]


@needs_data
@pytest.mark.parametrize("dirname,extra,limit", CAPTURE_DIRS)
def test_c01_captures(dirname, extra, limit):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    caps = harness.find_captures([dirname])
    if limit and os.environ.get("RTL433_FULL") != "1":
        caps = caps[:: max(1, len(caps) // limit)]
    results = []
    for p in caps:
        devs = get_devices() + (get_devices(keys=extra) if extra else [])
        results.append(harness.run_capture(p, devices=devs))
    s = harness.summarize(results)
    assert s["expected"] > 0, s
    assert s["strict"] == s["expected"], [str(r.path) for r in results if r.strict != len(r.expected)]


@needs_data
def test_c01_blueline_captures_with_id():
    from websdr.apps.ism.rtl433.devices.blueline import blueline_create
    if not harness.available(["blueline"]):
        pytest.skip("directory blueline not fetched")
    root = harness.tests_root() / "tests" / "blueline"
    n_exp = n_ok = 0
    for p in harness.find_captures(["blueline"]):
        arg = (p.parent / "protocol").read_text().split(":")[1].strip() if (p.parent / "protocol").exists() else None
        r = harness.run_capture(p, devices=[blueline_create(arg)])
        n_exp += len(r.expected)
        n_ok += r.strict
    assert n_exp == 16 and n_ok == n_exp, (root, n_exp, n_ok)
