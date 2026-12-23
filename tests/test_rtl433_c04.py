"""Tests of the rtl_433 device ports of chunk c04 (enocean_erp1 ... ge_coloreffects, incl. the completed fineoffset.c).

Fast unit tests use the example frames of the C comments (or frames built here with the checksum of the protocol),
and a capture test runs the decoders on the real rtl_433_tests captures of these devices (skipped when the data is
not available, see ``tests/rtl433_harness.py``).
"""
import os

import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import BitBuffer, get_devices, registry
from websdr.apps.ism.rtl433.bit_util import add_bytes, crc8, crc16, parity8, xor_bytes

registry.STRICT = True


# ----------------------------------------------------------------------------------------------------- helpers
def run(key, bb):
    """Run one device (by C key) on a bit buffer: returns (return code, events)."""
    dev = get_devices(keys=[key])[0]
    ret = dev.account(bb)
    return ret, dev.events


def bits_of(data, nbits=None):
    s = "".join("{:08b}".format(x) for x in data)
    return s if nbits is None else s[:nbits]


def bits_bb(*rows):
    """BitBuffer from rows given as strings of '0'/'1'."""
    bb = BitBuffer()
    for i, bits in enumerate(rows):
        if i:
            bb.add_row()
        for ch in bits:
            bb.add_bit(int(ch))
    return bb


def one(key, bb):
    ret, events = run(key, bb)
    assert ret > 0, ret
    assert len(events) >= 1
    return events[0]


def approx(a, b, tol=1e-3):
    return abs(a - b) <= tol


# ------------------------------------------------------------------------------------------- fineoffset.c
def test_wh51_example():
    bb = BitBuffer.from_code("{160}aaaaaa2dd4510 06b586e7f24f8d2ffffff3c28".replace(" ", "") + "80")
    ev = one("fineoffset_WH51", bb)
    assert ev["model"] == "Fineoffset-WH51" and ev["id"] == "006b58"
    assert ev["battery_mV"] == 1400 and ev["moisture"] == 36 and ev["boost"] == 3 and ev["ad_raw"] == 210


def test_wh0530_example():
    ev = one("fineoffset_WH0530", bits_bb("1111111" + bits_of(bytes.fromhex("38a28f0200ffe751"))))
    assert ev["model"] == "Fineoffset-WH0530" and ev["id"] == 138 and approx(ev["temperature_C"], 25.5)
    assert approx(ev["rain_mm"], 0.6)


def _alecto_v1_payload():
    b = bytearray([0x3A, 0x51, 0xC2, 0x64, 0x00, 0xFF])
    b.append(crc8(b, 6, 0x31, 0))
    return bytes(b)


def test_alecto_ws1200v1():
    ev = one("fineoffset_WH0530", bits_bb("1111111" + bits_of(_alecto_v1_payload())))
    assert ev["model"] == "Alecto-WS1200v1" and ev["id"] == 0xA5 and ev["battery_ok"] == 1
    assert approx(ev["temperature_C"], 5.0) and approx(ev["rain_mm"], 30.0)


def test_alecto_ws1200v2_and_dcf():
    b = bytearray(_alecto_v1_payload())
    b.append(add_bytes(b, 7) & 0xFF)
    b += bytes([0, 0, 0])
    ev = one("fineoffset_WH0530", bits_bb("1111111" + bits_of(b)))
    assert ev["model"] == "Alecto-WS1200v2" and ev["id"] == 0xA5 and approx(ev["temperature_C"], 5.0)

    d = bytearray([0x52, 0x4F, 0x00, 0x00, 0x20, 0x11, 0x23, 0x18, 0x45, 0x00])  # y m d h m, seconds byte = CRC
    d[9] = crc8(d, 9, 0x31, 0)
    d.append(add_bytes(d, 10) & 0xFF)
    ev = one("fineoffset_WH0530", bits_bb("1111111" + bits_of(d)))
    assert ev["model"] == "Alecto-WS1200v2" and ev["id"] == 0x4F and ev["radio_clock"].startswith("2020-11-23T18:45")


def test_wh5rb_rosenborg():
    b = bytearray([0x41, 0xB8, 0x55, 0x21])  # id 0x1B, temp -8.5 C, humidity 33
    b.append(crc8(b, 4, 0x31, 0))
    ev = one("fineoffset_wh5rb", bits_bb("1111111" + bits_of(b)))
    assert ev["model"] == "Rosenborg-66796" and ev["id"] == 27 and approx(ev["temperature_C"], -8.5)
    assert ev["humidity"] == 33


# ------------------------------------------------------------------------- Fine Offset FSK family (comment data)
def test_wh45_example():
    bb = BitBuffer.from_code("{200}aaaaaa2dd445003660027e364023002902290 74f".replace(" ", "") + "0" * 8)
    ev = one("fineoffset_wh45", bb)
    assert ev["model"] == "Fineoffset-WH45" and ev["id"] == 0x003660 and approx(ev["temperature_C"], 23.8)
    assert ev["humidity"] == 54 and ev["co2_ppm"] == 553 and approx(ev["pm2_5_ug_m3"], 3.5)


def test_wh46_example():
    bb = BitBuffer.from_code("{240}aaaaaa2dd44600 27f102b5334032403903 0b002a003601 90e416".replace(" ", "") + "0" * 8)
    ev = one("fineoffset_wh46", bb)
    assert ev["model"] == "Fineoffset-WH46" and ev["id"] == 0x0027f1 and approx(ev["temperature_C"], 29.3)
    assert ev["co2_ppm"] == 779 and approx(ev["pm1_ug_m3"], 4.2) and approx(ev["pm4_ug_m3"], 5.4)


def test_wn34_example():
    bb = BitBuffer.from_code("{120}aaaa2dd4340029650285446 6f32010".replace(" ", ""))
    ev = one("fineoffset_wn34", bb)
    assert ev["model"] == "Fineoffset-WN34" and ev["id"] == 0x2965 and approx(ev["temperature_C"], 24.5)
    assert ev["battery_mV"] == 1360


def test_ws80_example():
    bb = BitBuffer.from_code("{200}aaaaaaaa2dd4800a003b0000888a593818 6d1c00ffffd8df".replace(" ", "") + "00")
    ev = one("fineoffset_ws80", bb)
    assert ev["model"] == "Fineoffset-WS80" and ev["id"] == 0x0a003b and approx(ev["temperature_C"], 20.1)
    assert ev["humidity"] == 56 and ev["wind_dir_deg"] == 109 and approx(ev["wind_avg_m_s"], 2.4)


def test_wh55_example():
    bb = BitBuffer.from_code("{136}aaaaaa2dd4553 0cf55040289beaea42010".replace(" ", ""))
    ev = one("fineoffset_wh55", bb)
    assert ev["model"] == "Fineoffset-WH55" and ev["channel"] == 4 and ev["raw_value"] == 649
    assert ev["sensitivity"] == 1 and ev["alarm"] == 0


def test_wh31l_example():
    bb = BitBuffer.from_code("{141}aaaaaaaaaaa2dd457 8105c8058101df0b810".replace(" ", ""))
    ev = one("fineoffset_wh31l", bb)
    assert ev["model"] == "FineOffset-WH31L" and ev["state"] == "strike" and ev["storm_dist_km"] == 1
    assert ev["strike_count"] == 1


def _fsk_frame(prefix_hex, payload):
    return BitBuffer.from_code("{%d}%s" % (len(prefix_hex) * 4 + len(payload) * 8, prefix_hex + payload.hex()))


def test_wh43_built_frame():
    b = bytearray([0x43, 0x00, 0x12, 0x34, 0x41, 0x9A, 0x41, 0xAE])
    b.append(crc8(b, 8, 0x31, 0))
    b.append(add_bytes(b, 9) & 0xFF)
    ev = one("fineoffset_wh43", _fsk_frame("aa2dd4", b))
    assert ev["model"] == "Fineoffset-WH43" and ev["id"] == 0x001234
    assert ev["pm2_5_ug_m3"] == 0x019A // 10 and ev["estimated_pm10_0_ug_m3"] == 0x01AE // 10
    assert ev["battery_pct"] == 100 and ev["ext_power"] == 0 and ev["battery_ok"] == 1


def test_wh52_built_frame():
    b = bytearray(24)
    b[0:4] = bytes([0xA2, 0x12, 0x34, 0x56])
    b[4], b[5] = 0x61, 0x90  # boost 3, temp raw 0x190 = 400 -> 0.0 C
    b[6] = 42
    b[7], b[8] = 0x34, 0x12  # moisture raw 0x134 | (0x10 << 4), EC high nibble 2
    b[9], b[10] = 0x01, 0x00
    b[11] = 0x36
    b[20] = 75  # 1500 mV
    b[22] = crc8(b, 22, 0x31, 0)
    b[23] = add_bytes(b, 23) & 0xFF
    ev = one("fineoffset_wh52", _fsk_frame("aaaaaa2dd4", b))
    assert ev["model"] == "Fineoffset-WH52" and ev["id"] == "123456" and ev["moisture"] == 42 and ev["boost"] == 3
    assert approx(ev["temperature_C"], 0.0) and ev["battery_mV"] == 1500 and ev["ec_range"] == 3
    assert ev["moisture_raw"] == 0x134 and approx(ev["conductivity_uS_cm"], 0x20100 / 25.6, 0.01)


def test_ws90_example():
    b = bytes.fromhex("9000342b0077a4826239003e00003fff2000ba000026020 0ff9ff8000082924f".replace(" ", ""))
    assert len(b) == 32
    ev = one("fineoffset_ws90", _fsk_frame("aaaa2dd4", b))
    assert ev["model"] == "Fineoffset-WS90" and ev["id"] == 0x00342b and approx(ev["temperature_C"], 21.0)
    assert ev["humidity"] == 57 and ev["firmware"] == 130 and ev["rain_start"] == 0


def test_ws85_built_frame():
    b = bytearray(bytes.fromhex("85 00 28 EB 87 82 6F 00 83 00 3F FF 00 00 00 00 00 0B 00 00 FF EF FD 00 00 6B"))
    b += bytes(6)
    b[26] = crc8(b, 26, 0x31, 0)
    b[27] = add_bytes(b, 27) & 0xFF
    ev = one("fineoffset_ws85", _fsk_frame("aaaa2dd4", b))
    assert ev["model"] == "Fineoffset-WS85" and ev["id"] == 0x0028EB and ev["battery_mV"] == 0x87 * 20
    assert ev["firmware"] == 0x6B and ev["supercap_V"] == pytest.approx(1.1, abs=1e-3)


def test_wh1050_example_ook():
    payload = bytes.fromhex("5f5193480000124 6aa".replace(" ", ""))
    ev = run("fineoffset_wh1050", bits_bb("11111111" + bits_of(payload)))[1][0]
    assert ev["model"] == "Fineoffset-WH1050" and ev["msg_type"] == 5 and approx(ev["temperature_C"], 0.3)
    assert ev["humidity"] == 72 and approx(ev["rain_mm"], 1403.4)


def test_wh1050_time_message_fsk():
    b = bytearray([0x6F, 0x50, 0x22, 0x34, 0x56, 0x21, 0x03, 0x28])
    b.append(crc8(b, 8, 0x31, 0))
    bits = ("0" * 11 + bits_of(bytes.fromhex("aa2dd4")) + bits_of(b)).ljust(130, "0")
    ev = run("tfa_303151", bits_bb(bits))[1][0]
    assert ev["model"] == "TFA-303151" and ev["msg_type"] == 6 and ev["radio_clock"] == "2021-03-28T22:34:56"


def test_wh1080_weather_message():
    br = bytearray([0xFF, 0xA9, 0xE1, 0x5E, 0x3F, 0x32, 0x4B, 0x01, 0x38, 0x09, 0])
    br[10] = crc8(br, 10, 0x31, 0xFF)
    assert crc8(br, 11, 0x31, 0xFF) == 0
    ev = one("fineoffset_wh1080", bits_bb(bits_of(br)))
    assert ev["model"] == "Fineoffset-WHx080" and ev["subtype"] == 0 and ev["id"] == 0x9E and ev["battery_ok"] == 1
    assert approx(ev["temperature_C"], -5.0) and ev["humidity"] == 63 and ev["wind_dir_deg"] == 203
    assert approx(ev["wind_avg_km_h"], 61.2) and approx(ev["wind_max_km_h"], 91.8, 0.01) and approx(ev["rain_mm"], 93.6)


# ------------------------------------------------------------------------------------------------ other devices
def test_ert_scm_built_frame():
    b = bytearray([0x1F, 0x2A, 0x06, 0x19, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06])
    c = crc16(b[2:], 8, 0x6F63, 0)
    full = bytes(b) + bytes([c >> 8, c & 0xFF])
    assert crc16(full[2:12], 10, 0x6F63, 0) == 0
    ev = one("ert_scm", BitBuffer.from_code("{96}" + full.hex()))
    assert ev["model"] == "ERT-SCM" and ev["consumption_data"] == 0x010203 and ev["ert_type"] == 6
    assert ev["physical_tamper"] == 0 and ev["id"] == ((0x06 & 0x06) << 23) | 0x040506


def test_ert_idm_built_frame():
    b = bytearray(92)
    b[0:3] = bytes([0x16, 0xA3, 0x1C])
    b[3], b[5], b[6] = 92, 4, 7
    b[7:11] = (11278109).to_bytes(4, "big")
    b[11] = 246
    b[27:31] = (339972).to_bytes(4, "big")
    c = crc16(b[2:], 86, 0x1021, 0xD895)
    b[88], b[89] = c >> 8, c & 0xFF
    bits = "0" * 5 + bits_of(b) + "0" * 3
    ev = one("ert_idm", bits_bb(bits))
    assert ev["model"] == "IDM" and ev["id"] == 11278109 and ev["LastConsumptionCount"] == 339972
    assert ev["MeterType"] == "Electric" and len(ev["DifferentialConsumptionIntervals"]) == 47
    ev2 = one("ert_netidm", bits_bb(bits))
    assert ev2["model"] == "NETIDM" and len(ev2["DifferentialConsumptionIntervals"]) == 27


def test_esperanza_ews_example():
    row = "{42}0053e5690200"
    code = "{0}{0}" + "{0}".join([row] * 6) + "{0}"
    ev = one("esperanza_ews", BitBuffer.from_code(code))
    assert ev["model"] == "Esperanza-EWS" and ev["channel"] == 1 and ev["humidity"] == 74
    assert approx(ev["temperature_F"], 53.9, 0.05)  # (temp_raw - 900) / 10


def _esun_frame(t1, t2):
    b = bytearray([0xC0, t1 >> 4, ((t1 & 0xF) << 4) | (t2 >> 8), t2 & 0xFF])
    chk = sum(b) & 7
    for i in range(4):
        chk |= (1 ^ parity8(b[i])) << (4 + i)
    return bytes(b) + bytes([chk])


def test_esun_en2053():
    f = _esun_frame(200, 0xFD6).hex()
    ev = one("esun_en2053", BitBuffer.from_code("{40}%s/{40}%s" % (f, f)))
    assert ev["model"] == "Esun-EN2053" and ev["temperature_1_F"] == 200 and "temperature_2_F" not in ev


def test_eurochron_built_frame():
    f = "{36}%s" % bytes([0x5A, 0x10, 0x3C, 0x01, 0x20]).hex()[:9]
    ev = one("eurochron", BitBuffer.from_code("/".join([f] * 3)))
    assert ev["model"] == "Eurochron-TH" and ev["id"] == 0x5A and ev["humidity"] == 60 and ev["button"] == 1
    assert approx(ev["temperature_C"], 1.8)


def test_feron_remote():
    frame = bytes([0x12, 0x34, 0x85, 0x7A])
    inv = bytes(x ^ 0xFF for x in frame).hex()
    ev = one("feron", BitBuffer.from_code("{32}%s/{32}%s" % (inv, inv)))
    assert ev["model"] == "Feron-Remote" and ev["id"] == 0x1234 and ev["command"] == 0x85


def test_florabest():
    bits = bits_of(bytes([0x49, 0x09])) + "{:013b}".format(1000) + "0"
    if bits.count("1") % 2 == 0:
        bits = bits[:-1] + "1"
    ev = one("florabest", bits_bb(bits, bits, bits))
    assert ev["model"] == "Florabest-FBTH1" and ev["id"] == 0x4909 and approx(ev["temperature_F"], 10.0, 0.01)


def test_fordremote_example():
    bb = BitBuffer.from_code("{1}80 {9}0080 {1}80 {78}03e001e4e09052973960")
    ev = one("fordremote", bb)
    assert ev["model"] == "Ford-CarRemote" and ev["id"] == 0x03E001 and ev["code"] == 0x97


def test_fs20_built_frame():
    def pbyte(x):
        return "{:08b}{}".format(x, parity8(x))

    hc1, hc2, addr, cmd = 0x12, 0x34, 0x56, 0x11
    chk = (hc1 + hc2 + addr + cmd + 6) & 0xFF
    bits = "0" * 12 + "1" + "".join(pbyte(x) for x in (hc1, hc2, addr, cmd, chk)) + "0"
    inv = "".join("1" if c == "0" else "0" for c in bits)
    ev = one("fs20", bits_bb("1" * 8 + inv))
    assert ev["model"] == "FS20" and ev["command"] == "on, last value" and ev["ext"] == 0


def test_fsl_scoreboard_built_frame():
    def manchester(bits):
        return "".join("01" if c == "1" else "10" for c in bits)

    nybbles = [3, 5, 2, 0xF, 1, 1, 0, 0]  # field 5, value 10
    data = "".join("{:04b}".format(n) for n in nybbles)
    block = "111" + manchester(data) + "10" + "000"
    assert len(block) == 72
    row = "10" * 19 + block * 10
    ev = one("fsl_scoreboard", bits_bb(row))
    assert ev["model"] == "FSL-Scoreboard" and ev["id"] == 5 and ev["value"] == 10


def test_ft004b_example():
    ev = one("ft004b", BitBuffer.from_code("{137}2fcf247821c8bf3c91e08722fcf247821c80"))
    assert ev["model"] == "FT-004B" and -40 < ev["temperature_C"] < 100


def test_funkbus_remote():
    def put(bits, start, n, val):
        for i in range(n):
            bits[start + i] = (val >> i) & 1

    bits = [0] * 48
    put(bits, 0, 4, 0x4)
    put(bits, 4, 4, 0x3)
    put(bits, 8, 20, 0x12345)
    put(bits, 33, 3, 2)  # command
    put(bits, 36, 2, 1)  # group
    put(bits, 39, 2, 2)  # action
    row = bytearray(6)

    def pack():
        for i in range(6):
            row[i] = int("".join(str(x) for x in bits[i * 8:i * 8 + 8]), 2)

    pack()
    from websdr.apps.ism.rtl433.devices.funkbus import calc_checksum
    from websdr.apps.ism.rtl433.bit_util import reflect4
    cs = calc_checksum(row, 43)
    put(bits, 43, 1, cs >> 4)
    put(bits, 44, 4, reflect4(cs & 0xF))
    pack()
    ev = one("funkbus_remote", BitBuffer.from_code("{48}" + bytes(row).hex()))
    assert ev["model"] == "Funkbus-Remote" and ev["id"] == 0x12345 and ev["command"] == 2 and ev["group"] == 1
    assert ev["action"] == 2 and ev["battery_ok"] == 1


def test_gangqi_remote():
    b = bytearray([0xAB, 0xCD, 0xDD])
    b.append((0xC8 - sum(b)) & 0xFF)
    bits = bits_of(b) + "00"
    inv = "".join("1" if c == "0" else "0" for c in bits)
    ev = one("gangqi", bits_bb(inv))
    assert ev["model"] == "GangQi-Remote" and ev["id"] == 0xABCD and ev["button"] == 0xD


def test_gasmate_ba1008_example():
    ev = one("gasmate_ba1008", BitBuffer.from_code("{32}F4040BFB"))
    assert ev["temperature_C"] == -4
    ev = one("gasmate_ba1008", BitBuffer.from_code("{32}F0230FDC"))
    assert ev["temperature_C"] == 23


def test_ge_coloreffects_built_frame():
    def enc(bits):
        return "".join("10" if c == "0" else "1100" for c in bits)

    frame = "00" + "001111" + "{:08b}".format(0xAA) + "0"
    bits = "11001100" * 5 + "11111111" + "00000000" + enc(frame) + "0" * 8
    ev = one("ge_coloreffects", bits_bb(bits))
    assert ev["model"] == "GE-ColorEffects" and ev["id"] == 0x0F and ev["command"] == "on"


def _enocean_row(telegram):
    """Inverted 8-of-12 coded bits with the 0x55 0x20 (11 bit) preamble, as received."""
    out = "01010101001"
    for n, byte in enumerate(telegram):
        d = "{:08b}".format(byte)
        more = "01" if n < len(telegram) - 1 else "00"
        out += d[0:3] + str(1 - int(d[2])) + d[3:6] + str(1 - int(d[5])) + d[6:8] + more
    return "".join("1" if c == "0" else "0" for c in out) + "11"


def test_enocean_erp1_built_frame():
    data = bytes([0xA5, 0x01, 0x02, 0x03, 0x04])
    telegram = data + bytes([crc8(data, len(data), 0x07, 0)])
    ev = one("enocean_erp1", bits_bb(_enocean_row(telegram)))
    assert ev["model"] == "EnOcean-ERP1" and ev["telegram"].startswith("a501020304")


# ------------------------------------------------------------------------ registration
def test_all_devices_registered():
    keys = ["enocean_erp1", "ert_idm", "ert_netidm", "ert_scm", "esa_energy", "esic_emt7110", "esperanza_ews",
            "esun_en2053", "eurochron", "feron", "fineoffset_wh1050", "tfa_303151", "fineoffset_wh1080",
            "fineoffset_wh1080_fsk", "fineoffset_wh31l", "fineoffset_wh43", "fineoffset_wh45", "fineoffset_wh46",
            "fineoffset_wh52", "fineoffset_wh55", "fineoffset_wn34", "fineoffset_ws80", "fineoffset_ws85",
            "fineoffset_ws90", "florabest", "flowis", "fordremote", "forever_young_rth11", "fs20", "fsl_scoreboard",
            "ft004b", "funkbus_remote", "gangqi", "gasmate_ba1008", "ge_coloreffects", "fineoffset_WH2",
            "fineoffset_wh5rb", "fineoffset_WH25", "fineoffset_WH51", "fineoffset_WH0530"]
    got = {d.key for d in get_devices(keys=keys)}
    assert got == set(keys)


# ------------------------------------------------------------------------------------- real captures
needs_data = pytest.mark.skipif(not harness.available(), reason="rtl_433_tests not available (RTL433_TESTS)")

# test directory -> device keys to run (devices disabled by default must be selected explicitly)
CAPTURE_DIRS = {
    "ert": None, "idm": None, "esa": ["esa_energy"], "ESIC-EMT7110_power_meter": None, "esperanza_ews": None,
    "esun_en2053": None, "eurochron-th": ["eurochron"], "feron": ["feron"], "florabest": None, "flowis": None,
    "forever_young_rth11": None, "fsl_scoreboard": None, "ft004b": None, "funkbus": None, "gangqi": None,
    "ge-coloreffects-remote": None, "alecto_ws_1200": None, "xc0348": None, "froggit_wh1080_Pass14c": None,
    "TFA_30.3151_TempHumidWindRain": None, "fineoffset_ws90": None, "ecowitt": None,
}


@needs_data
@pytest.mark.parametrize("dirname", sorted(CAPTURE_DIRS))
def test_c04_captures(dirname):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    keys = CAPTURE_DIRS[dirname]
    caps = harness.find_captures([dirname])
    if os.environ.get("RTL433_FULL") != "1":
        caps = caps[:: max(1, len(caps) // 3)][:3]  # a small spread sample of every directory
    results = [harness.run_capture(p, devices=get_devices(keys=keys) if keys else None) for p in caps]
    s = harness.summarize(results)
    assert s["expected"] > 0, s
    assert s["strict"] == s["expected"], [str(r.path) for r in results if r.strict != len(r.expected)]


@needs_data
def test_c04_fineoffset_wh5rb_capture():
    p = harness.tests_root() / "tests/fineoffset/fineoffset_wh2/02/g007_433.92M_250k.cu8"
    if not p.exists():
        pytest.skip("capture not fetched")
    r = harness.run_capture(p, devices=get_devices(keys=["fineoffset_wh5rb"]))
    assert r.strict == len(r.expected) == 1
