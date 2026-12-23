"""Tests of the rtl_433 device ports of chunk c02 (bresser_*, bt_rain, burnhardbbq, calibeur, cardin, cavius, ced7000,
celsia_czc1, chamberlain_*, chrysler/code_alarm/compustar/continental car remotes, chuango, cmr113, companion_wtr001,
cotech_*, ctt_life_power_hybrid).

Unit tests use frames from the comments of the C sources (or frames built with the checksum helpers where the C file
has no complete example); the capture tests run the real rtl_433_tests captures and are skipped when the data is not
available (see ``tests/rtl433_harness.py``). ``RTL433_FULL=1`` runs every capture.
"""
import os

import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import BitBuffer, get_devices, registry
from websdr.apps.ism.rtl433.bit_util import crc8, lfsr_digest16

registry.STRICT = True

C02_KEYS = [
    "bresser_3ch", "bresser_3ch_v0", "bresser_5in1", "bresser_6in1", "bresser_7in1", "bresser_garden",
    "bresser_leakage", "bresser_lightning", "bresser_st1005h", "bt_rain", "burnhardbbq", "calibeur_RF104", "cardin",
    "cavius", "cavius_door", "ced7000", "celsia_czc1", "chamberlain_code", "chamberlain_cwpirc",
    "chrysler_car_remote", "chuango", "cmr113", "code_alarm_frdpc2000_car_remote", "companion_wtr001",
    "compustar_1wg3r", "continental_car_remote", "honda_keyfob", "cotech_36_7900", "cotech_36_7959",
    "cotech_36_9231", "cotech_ft0203", "ctt_life_power_hybrid",
]


def run(key, bb):
    """Run one device on a bit buffer; returns (return code, events)."""
    dev = get_devices(keys=[key])[0]
    n = dev.account(bb)
    return n, dev.events


def bits_code(bits):
    return "{%d}%s" % (len(bits), format(int(bits, 2) << (-len(bits) % 4), "0%dx" % ((len(bits) + 3) // 4)))


def test_all_devices_registered():
    keys = {d.key for d in get_devices(keys=C02_KEYS)}
    assert keys == set(C02_KEYS)


def test_bresser_3ch_constructed():
    # id 0x12, battery ok, channel 1, 64.4 F (raw 900 + 644-... ), humidity 55; bytes are inverted on the air
    temp_raw = 900 + 540                          # 54.0 F offset 90: (raw - 900) / 10
    b = [0x12, 0x10 | (temp_raw >> 8), temp_raw & 0xFF, 55]
    b.append((b[0] + b[1] + b[2] + b[3]) & 0xFF)
    code = "".join("{40}" + "".join("%02x" % (~x & 0xFF) for x in b) for _ in range(3))
    n, ev = run("bresser_3ch", BitBuffer.from_code(code))
    assert n == 1
    assert ev[0] == {"model": "Bresser-3CH", "id": 0x12, "channel": 1, "battery_ok": 1,
                     "temperature_F": pytest.approx(54.0, abs=1e-4), "humidity": 55, "mic": "CHECKSUM"}


def test_bresser_3ch_bad_checksum():
    code = "".join("{40}ffffffffff" for _ in range(3))
    n, ev = run("bresser_3ch", BitBuffer.from_code(code))
    assert n == 0 and not ev


def test_bresser_6in1_c_sample():
    # "aaaa2dd4e3ae1870079341ffffff0000221201fff279 [Batt ok]" soil moisture sensor (type 4)
    n, ev = run("bresser_6in1", BitBuffer.from_code("{176}aaaa2dd4e3ae1870079341ffffff0000221201fff279"))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Bresser-6in1" and e["sensor_type"] == 4 and e["battery_ok"] == 1
    assert e["id"] == 0x18700793 and e["channel"] == 1 and e["mic"] == "CRC"
    assert "wind_avg_m_s" not in e and "moisture" in e


def test_bresser_6in1_bad_digest():
    n, ev = run("bresser_6in1", BitBuffer.from_code("{176}aaaa2dd4e3ae1870079341ffffff0000221201fff278"))
    assert n == 0 and not ev


def test_bresser_7in1_co2_sample():
    # whitened CO2 sample from the C comments: XOR form 701c 7d28 0673 ... -> co2 673 ppm
    n, ev = run("bresser_7in1", BitBuffer.from_code("{248}aaaaaa2dd4dab6d782acd9a1ad9aad9aad9aaaaaaaaaaaaaaaaae99aaaaa00"))
    assert n == 1
    assert ev[0]["model"] == "Bresser-CO2" and ev[0]["co2_ppm"] == 673 and ev[0]["channel"] == 1


def test_bresser_7in1_hcho_sample():
    n, ev = run("bresser_7in1", BitBuffer.from_code("{248}aaaaaa2dd43f2dc4a5aaafb1aaa8aaa8aaa8aaaaaaaaaaaaaaaae9feaaaa00"))
    assert n == 1
    assert ev[0]["model"] == "Bresser-HCHOVOC" and ev[0]["hcho_ppb"] == 5 and ev[0]["voc_level"] == 4


def test_bresser_leakage_sample():
    # "C7 70 35 97 04 08 57 70 00 00 00 00 00 00 00 00 03 FF ..." [CH7] (message after the aa aa 2d d4 preamble)
    msg = "c7703597040857700000000000000000" + "03ff"
    n, ev = run("bresser_leakage", BitBuffer.from_code("{176}aaaa2dd4" + msg + "00" * 4))
    assert n == 1
    assert ev[0] == {"model": "Bresser-Leakage", "id": 0x35970408, "channel": 7, "battery_ok": 1, "alarm": 0,
                     "startup": 1}


def test_bresser_lightning_constructed():
    # build an air frame for the decoder: type 9, channel 0, storm distance 12 km, ID 0x1234
    raw = bytearray(10)
    raw[2:4] = bytes([0x12 ^ 0xaa, 0x34 ^ 0xaa])
    raw[4] = 0x00 ^ 0xaa
    raw[5] = 0x50 ^ 0xaa                         # counter BCD 005 (battery bit read before de-whitening)
    raw[5] &= ~0x08                              # battery ok
    raw[6] = 0x90                                # STYPE 9, STARTUP 0, CH 0 (read before de-whitening)
    raw[7] = 12 ^ 0xaa
    raw[8:10] = bytes([0x11 ^ 0xaa, 0x22 ^ 0xaa])
    msg = bytes(x ^ 0xaa for x in raw)
    chk = lfsr_digest16(msg[2:], 8, 0x8810, 0xabf9) ^ 0x899e
    raw[0], raw[1] = (chk >> 8) ^ 0xaa, (chk & 0xFF) ^ 0xaa
    n, ev = run("bresser_lightning", BitBuffer.from_code("{112}aaaa2dd4" + raw.hex()))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Bresser-Lightning" and e["id"] == 0x1234 and e["storm_dist_km"] == 12
    assert e["battery_ok"] == 1 and e["startup"] == 1 and e["mic"] == "CRC"


def test_bresser_st1005h_sample():
    # "0 01111101 0 0 00 000010110001 1000110 110100   70%  17.7°"
    row = "0" + "01111101" + "0" + "0" + "00" + "000010110001" + "1000110" + "110100"
    assert len(row) == 38
    n, ev = run("bresser_st1005h", BitBuffer.from_rows([row, row, row]))
    assert n == 1
    assert ev[0] == {"model": "Bresser-ST1005H", "id": 0x7d, "channel": 1, "battery_ok": 1, "button": 0,
                     "temperature_C": pytest.approx(17.7), "humidity": 70, "mic": "CHECKSUM"}


def test_bresser_st1005h_negative_temperature():
    # "0 11000010 0 1 00 111101011100 1010011 000010   83% -16.4°"
    row = "0" + "11000010" + "0" + "1" + "00" + "111101011100" + "1010011" + "000010"
    n, ev = run("bresser_st1005h", BitBuffer.from_rows([row, row, row]))
    assert n == 1 and ev[0]["temperature_C"] == pytest.approx(-16.4) and ev[0]["humidity"] == 83 \
        and ev[0]["button"] == 1


def test_bresser_5in1_c_sample():
    # "ed ee 46 ff ff ff ef 9f ff 8b 7d eb ff 12 11 b9 00 00 00 10 60 00 74 82 14 00 00 00 (Rain Gauge)"
    hexs = "aaaaaa2dd4" + "edee46ffffffef9fff8b7debff1211b90000001060007482140000"
    n, ev = run("bresser_5in1", BitBuffer.from_code("{%d}%s" % (len(hexs) * 4, hexs)))
    assert n == 1 and ev[0]["model"] == "Bresser-ProRainGauge" and ev[0]["id"] == 0x11
    assert "humidity" not in ev[0]


def test_cardin_constructed():
    # b[2] & 0x3f = 0x03 -> "11R"; no dip switch pressed
    n, ev = run("cardin", BitBuffer.from_code("{24}000003"))
    assert n == 1 and ev[0] == {"model": "Cardin-S466", "dipswitch": "---------", "rbutton": "11R"}
    n, ev = run("cardin", BitBuffer.from_code("{24}ff0003"))    # dips 1..5,7..9 -> 'o'
    assert n == 1 and ev[0]["dipswitch"] == "ooooo-ooo"
    n, ev = run("cardin", BitBuffer.from_code("{24}000001"))
    assert n == 0


def test_cavius_door_constructed():
    pre = bytes([0xaa, 0xaa, 0xaa, 0xd3, 0x15, 0x27])
    b = bytearray([0xfd, 0xdc, 0x3c, 0xe3, 0x12, 0x65, 0x33, 0x24, 0])
    b[8] = crc8(b, 8, 0x07, 0x00)
    row = (pre + b).hex()
    n, ev = run("cavius_door", BitBuffer.from_code("{%d}%s" % (len(row) * 4, row)))
    assert n == 1
    assert ev[0] == {"model": "Cavius-Door", "id": "dc3ce3126533", "state": "closed", "counter": 253, "mic": "CRC"}
    b[7] = 0x25
    b[8] = crc8(b, 8, 0x07, 0x00)
    row = (pre + b).hex()
    n, ev = run("cavius_door", BitBuffer.from_code("{%d}%s" % (len(row) * 4, row)))
    assert ev[0]["state"] == "open"


def test_cotech_36_7959_c_sample():
    # "{112}c6880000e80000846d20fffbfb39" preceded by the 12 bit preamble 0x014
    n, ev = run("cotech_36_7959", BitBuffer.from_code("{124}014c6880000e80000846d20fffbfb39"))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Cotech-367959" and e["id"] == 0x68 and e["battery_ok"] == 0 and e["mic"] == "CRC"
    assert "light_lux" not in e and "uvi" not in e         # uvi 0xfb: no light sensor


def test_cotech_36_7900_constructed():
    # 12 bit marker 0xab8, 12 bit temperature (raw 215 -> 21.5 C), 24 zero bits, 12 bit rain counter 0x123
    row = "ab80d7000000123"
    n, ev = run("cotech_36_7900", BitBuffer.from_code("".join("{60}" + row for _ in range(8))))
    assert n == 1
    assert ev[0] == {"model": "Cotech-367900", "id": 0xab80, "temperature_C": pytest.approx(21.5), "rain_raw": 0x123}


def test_cotech_ft0203_constructed():
    b = bytearray([0x14, 0x12, 0x30, 100, 120, 200, 0xff, 0xff, 0])
    b[8] = crc8(b, 8, 0x31, 0xc0)
    n, ev = run("cotech_ft0203", BitBuffer.from_code("{72}" + b.hex()))
    assert n == 1
    assert ev[0]["model"] == "Cotech-FT0203" and ev[0]["wind_avg_m_s"] == pytest.approx(10.0) \
        and ev[0]["wind_max_m_s"] == pytest.approx(12.0) and ev[0]["wind_dir_deg"] == 200


def test_cotech_36_9231_constructed():
    b = bytearray(15)
    b[0], b[1], b[2], b[3], b[4], b[5] = 0xd4, 0x42, 0x00, 25, 30, 90
    b[8], b[9], b[10] = 0x01, 0xf4, 55                # temp raw 0x1f4 = 500 -> 10.0 F
    b[14] = crc8(b, 14, 0x31, 0x00)
    n, ev = run("cotech_36_9231", BitBuffer.from_code("{120}" + b.hex()))
    assert n == 1 and ev[0]["temperature_F"] == pytest.approx(10.0) and ev[0]["humidity"] == 55


def test_ctt_tag_c_sample():
    # "AA AA AA D3 91 78 55 4C 33 58" from the C comments
    n, ev = run("ctt_life_power_hybrid", BitBuffer.from_code("{80}aaaaaad391 78554c3358".replace(" ", "")))
    assert n == 1
    assert ev[0] == {"model": "CTT-Tag", "id": 0x78554C33, "valid_motus": 1, "mic": "CRC"}


def test_chrysler_constructed():
    # reflected+inverted bytes: id 0x12345678, button 0x1 (Unlock), checksum
    raw = bytearray([0x12, 0x34, 0x56, 0x78, 0x10])
    raw.append(sum(raw) & 0xFF)
    wire = bytearray(int("{:08b}".format(x)[::-1], 2) for x in raw)       # reflect each byte
    wire = bytearray(~x & 0xFF for x in wire)                             # inverted on the air
    n, ev = run("chrysler_car_remote", BitBuffer.from_code("{48}" + wire.hex()))
    assert n == 1
    assert ev[0] == {"model": "Chrysler-CarRemote", "id": "12345678", "button_code": 1, "button_str": "Unlock",
                     "mic": "CHECKSUM"}


# --------------------------------------------------------------------------------------------- real captures
needs_data = pytest.mark.skipif(not harness.available(), reason="rtl_433_tests not available (RTL433_TESTS)")

CAPTURE_DIRS = [
    "bresser_3ch", "bresser_5in1", "bresser_6in1", "bresser_garden", "BurnhardBBQ", "calibeur", "cardin", "celsia-czc1",
    "chamberlain", "chamberlain_cwpirc", "chrysler_car_remote", "chuango", "cmr113", "code-alarm", "companion_wtr001",
    "compustar", "continental", "Cotech_36_7900", "cotech/cotech_36-7959", "ctt_life_power_hybrid", "cavius",
]


@needs_data
@pytest.mark.parametrize("dirname", CAPTURE_DIRS)
def test_c02_captures(dirname):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    caps = harness.find_captures([dirname])
    if dirname == "cavius":
        caps = [c for c in caps if "door" not in c.parts]     # the door captures need a manual detection level
    if os.environ.get("RTL433_FULL") != "1":
        caps = caps[:: max(1, len(caps) // 3)]               # a spread sample of every directory
    bad = []
    expected = strict = 0
    for p in caps:
        r = harness.run_capture(p, devices=get_devices(keys=C02_KEYS))
        expected += len(r.expected)
        strict += r.strict
        if r.strict != len(r.expected):
            bad.append(str(p))
    assert expected > 0
    assert strict == expected, bad
