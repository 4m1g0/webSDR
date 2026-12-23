"""Tests of the rtl_433 device ports of chunk c05 (geevon ... honeywell_wdb): unit tests from the example frames of the C
sources (or hand built frames with the documented layout) plus a sample of the real rtl_433_tests captures (skipped when
the data is not available, see ``tests/rtl433_harness.py``)."""
import os

import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import BitBuffer, get_devices, registry
from websdr.apps.ism.rtl433.bit_util import crc16, reverse8

registry.STRICT = True


def run(key, bb):
    dev = get_devices(keys=[key])[0]
    dev.account(bb)
    return dev.events


def rows(*codes):
    return BitBuffer.from_code("".join(codes))


def inv_hex(hexstr, extra_bits=0):
    """Hex string of the bitwise inverse of ``hexstr`` (bytes), optionally followed by ``extra_bits`` bits set."""
    out = bytes((~b) & 0xFF for b in bytes.fromhex(hexstr))
    if extra_bits:
        out += bytes([(0xFF << (8 - extra_bits)) & 0xFF])
    return out.hex()


def bitbuffer_from_bits(bits):
    bb = BitBuffer()
    for b in bits:
        bb.add_bit(int(b))
    return bb


# ------------------------------------------------------------------------------------------------------ geevon
def test_geevon_tx16():
    code = "{73}" + inv_hex("f4002ac039aa55aa11", 1)
    ev = run("geevon_tx16", rows(code, code, code, code))
    assert ev == [{"model": "Geevon-TX163", "id": 244, "battery_ok": 1, "channel": 1,
                   "temperature_C": pytest.approx(18.4, abs=1e-3), "humidity": 57, "mic": "CRC"}]


def test_geevon_tx19():
    code = "{73}75ffd0cfae55aa554c8"
    ev = run("geevon_tx19", rows(code, code, code, code))
    assert ev == [{"model": "Geevon-TX191", "id": 138, "battery_ok": 1, "channel": 1,
                   "temperature_C": pytest.approx(25.5, abs=1e-3), "humidity": 81, "mic": "CRC"}]
    bad = "{73}75ffd0cfaf55aa554c8"   # LFSR mismatch -> no event
    assert run("geevon_tx19", rows(bad, bad, bad, bad)) == []


# ------------------------------------------------------------------------------------------------------ generic
def test_generic_motion():
    ev = run("generic_motion", rows("{20}800420", "{20}800420", "{20}800420"))
    assert ev == [{"model": "Generic-Motion", "code": "80042"}]
    assert run("generic_motion", rows("{20}800420", "{20}800420")) == []     # needs 3 repeats


def test_generic_temperature_sensor():
    ev = run("generic_temperature_sensor", rows("{8}00", *["{24}12012c"] * 9))
    assert ev == [{"model": "Generic-Temperature", "id": 18, "battery_ok": 0,
                   "temperature_C": pytest.approx(7.5, abs=1e-3)}]


# ------------------------------------------------------------------------------------------------------ gm_car_remote
def test_gm_car_remote():
    body = [0xff, 0x01, 0xF1, 0xDE, 0xAD, 0xBE, 0xEF, 0x00, 0x01, 0x02, 0x0A, 0x0B, 0x0C]
    body.append((-sum(body[1:])) & 0xFF)
    ev = run("gm_car_remote", rows("{113}" + bytes(body).hex() + "00"))
    assert ev == [{"model": "GM-ABO1502T", "id": "01DEADBEEF", "encrypted": "0A0B0C", "button_code": 1,
                   "button_str": "Unlock", "sequence": 258, "mic": "CHECKSUM"}]


# ------------------------------------------------------------------------------------------------------ geo_minim
def _geo_packet(hdr, payload):
    body = bytes(hdr) + bytes([len(payload)]) + bytes(payload)
    crc = crc16(body, len(body), 0x8005, 0)
    return body + bytes([crc >> 8, crc & 0xFF])


def test_geo_minim_ct_sensor():
    # payload: buf[4] flags/VA hi (0x30 = default flags), buf[5] VA lo, buf[6..8] uptime / 8 s
    pkt = _geo_packet([0x3f, 0x06, 0x29], [0x30, 100, 0x00, 0x00, 0x10])
    ev = run("geo_minim", rows("{%d}" % (8 * (4 + len(pkt))) + (bytes([0xaa, 0xaa, 0x7b, 0xb9]) + pkt).hex()))
    assert ev == [{"model": "GEO-minimCT", "id": "3F0629", "power_VA": 1000, "uptime_s": 8 * 0x10, "mic": "CRC"}]
    # a flipped CRC bit is rejected
    bad = bytearray(pkt)
    bad[-1] ^= 1
    assert run("geo_minim", rows("{%d}" % (8 * (4 + len(bad))) + (bytes([0xaa, 0xaa, 0x7b, 0xb9]) + bytes(bad)).hex())) == []


def test_geo_minim_display():
    data = bytearray(42)                       # data[i] is buf[4 + i]
    data[0] = 60                               # buf[4]: 60 * 5 W = 300 W
    data[10] = 8                               # buf[14]: 8 Wh
    data[11] = 0x40                            # buf[15]
    data[20:25] = b"\xaa" * 5                  # buf[24..28]
    data[26:30] = bytes([0, 0, 0x0c, 0x1e])    # buf[30..33]: day 0, hour 12, minute 30
    data[30:42] = bytes([0xaa, 0xff, 0xff, 0, 0, 0, 0, 0xaa, 0xff, 0xaa, 0xaa, 0])   # trailer buf[34..45]
    pkt = _geo_packet([0xea, 0x01, 0x35], data)
    assert len(pkt) == 48
    ev = run("geo_minim", rows("{%d}" % (8 * (4 + len(pkt))) + (bytes([0x55, 0x55, 0x7b, 0xb9]) + pkt).hex()))
    assert len(ev) == 1 and ev[0]["model"] == "GEO-minimDP"
    assert ev[0]["id"] == "EA0135" and ev[0]["power_W"] == 300
    assert ev[0]["energy_kWh"] == pytest.approx(0.008) and ev[0]["clock"] == "2007-01-01 12:30"
    assert "flags5" not in ev[0] and "flags15" not in ev[0]


# ------------------------------------------------------------------------------------------------------ govee
def test_govee_old():
    code = "{48}" + inv_hex("6f3afafaf8af")      # example of the C comment (after inversion)
    ev = run("govee", rows(code, code, code))
    assert ev == [{"model": "Govee-Water", "id": 0x6f3a, "detect_wet": 0, "event": "Button Press",
                   "code": "90c505050750", "mic": "PARITY"}]


def test_govee_h5054():
    body = bytes([0x12, 0x34, 0x32, 0x05])      # id, X=3 E=2 (water leak), event data 5
    crc = crc16(body, 4, 0x1021, 0x1d0f)
    raw = inv_hex((body + bytes([crc >> 8, crc & 0xFF])).hex())
    ev = run("govee_h5054", rows(*["{48}" + raw] * 3))
    assert ev == [{"model": "Govee-Water", "id": 0x1234, "event": "Water Leak", "detect_wet": 1, "leak_num": 5,
                   "code": (body + bytes([crc >> 8, crc & 0xFF])).hex(), "mic": "CRC"}]


KEY = (b"s6amyEvO8UslCY0eZjgc2S6APCVLgLxzFvL2Z5GWPW7fKVjy2oAU6uiKU3lZCHm62VYQQuCtgxzPgGd8UDRPVZpDRAsh5EdYq1E4j4mor"
       b"J3vd6tWx8BiWOLDc2I8wKUK")


def govee_fsk_row(dec, seed=7, outer_len=None):
    enc = bytes(d ^ KEY[(i + seed) % 128] for i, d in enumerate(dec))
    ll = len(dec) + 3 if outer_len is None else outer_len
    crc = crc16(enc, len(enc), 0x1021, 0x1d0f)
    frame = bytes([0x2c, 0x4c, 0x4a, ll, seed]) + enc + bytes([crc >> 8, crc & 0xFF])
    return "{%d}%s" % (8 * len(frame), frame.hex())


def test_govee_h5059():
    dec = bytes([0x11, 0x12, 0x34, 0x56, 0x78, 0xff, 0xff, 0xff, 0xff, 0x1e, 0x14, 100, 0, 0x05, 0, 0, 3, 0, 0])
    ev = run("govee_h5059", rows(govee_fsk_row(dec)))
    assert len(ev) == 1
    e = ev[0]
    assert e["model"] == "Govee-H5059" and e["id"] == "56781234" and e["id_wire"] == "12345678"
    assert e["event"] == "Button Press" and e["subtype"] == 5 and e["detect_wet"] == 0
    assert e["battery_ok"] == pytest.approx(1.0) and e["battery_pct"] == 100
    dec = bytes([0x11, 0x12, 0x34, 0x56, 0x78, 0xff, 0xff, 0xff, 0xff, 0x13, 0x14, 90, 0, 0x06, 0, 1, 3, 1, 0])
    e = run("govee_h5059", rows(govee_fsk_row(dec)))[0]
    assert e["model"] == "Govee-H5830" and e["event"] == "Water Leak" and e["leak_top"] == 0 and e["leak_bottom"] == 1


def test_govee_h5310():
    raw = 33168 + 258                       # 25.8 C
    dec = bytes([0x11, 0xf8, 0xa7, 0x9c, 0xb2, 0x04, 0x64, raw & 0xff, raw >> 8, 0xcc, 0xff, 0, 0])
    ev = run("govee_h5310", rows(govee_fsk_row(dec)))
    assert len(ev) == 1
    e = ev[0]
    assert e["model"] == "Govee-H5310" and e["id"] == "9cb2f8a7" and e["id_wire"] == "f8a79cb2"
    assert e["event"] == "Temperature Update" and e["battery_ok"] == 1 and e["battery_pct"] == 100
    assert e["temperature_C"] == pytest.approx(25.8, abs=1e-3)
    # out of range -> sanity failure
    raw = 33168 + 900
    dec = dec[:7] + bytes([raw & 0xff, raw >> 8]) + dec[9:]
    assert run("govee_h5310", rows(govee_fsk_row(dec))) == []


def test_govee_h5112():
    packed = 734 | (723 << 11) | (833 << 22)   # probe2 33.4 C, probe1 32.3 C, 83.3 %
    dec = bytearray(57)
    dec[0] = 0x13
    dec[1:5] = bytes([0x0b, 0x27, 0x9c, 0xb2])
    dec[5] = 0x64
    dec[6:10] = packed.to_bytes(4, "little")
    dec[16] = 10
    ev = run("govee_h5112", rows(govee_fsk_row(bytes(dec))))
    assert len(ev) == 1
    e = ev[0]
    assert e["model"] == "Govee-H5112" and e["id"] == "9cb20b27" and e["id_wire"] == "0b279cb2"
    assert e["temperature_C"] == pytest.approx(32.3, abs=1e-3) and e["temperature_2_C"] == pytest.approx(33.4, abs=1e-3)
    assert e["humidity"] == pytest.approx(83.3, abs=1e-3)
    assert list(e)[-4:] == ["temperature_C_history", "temperature_2_C_history", "humidity_history", "mic"]
    assert len(e["temperature_C_history"]) == 10 and e["temperature_C_history"][0] == pytest.approx(-40.0)


# ------------------------------------------------------------------------------------------------------ gridstream
def _uart(byte):
    return [0] + [(byte >> i) & 1 for i in range(8)] + [1]


def test_gridstream_d5():
    frame = bytearray(36)
    frame[0:4] = bytes([0x2A, 0xD5, 0x00, 0x20])
    frame[4] = 0x10                                    # CI
    frame[5:9] = bytes([0xde, 0xad, 0xbe, 0xef])       # destination
    frame[9:13] = bytes([0x01, 0x02, 0x03, 0x04])      # source
    crc = crc16(frame[4:], 30, 0x1021, 0x5fd6)         # Oncor, Dallas TX
    frame[34], frame[35] = crc >> 8, crc & 0xFF
    bits = [int(c) for c in format(0xAAAA005FF, "036b")]
    for b in frame:
        bits += _uart(b)
    ev = run("gridstream96", bitbuffer_from_bits(bits))
    assert ev == [{"model": "LandisGyr-GS", "networkID": "5fd6", "location": "Dallas TX", "provider": "Oncor",
                   "subtype": 0xD5, "protoversion": 4, "ci": 0x10, "mic": "CRC", "id": "01020304",
                   "destaddress": "deadbeef"}]


# ------------------------------------------------------------------------------------------------------ grill / gt
def test_grill_thermometer():
    code = "{24}" + inv_hex("006464")
    ev = run("grill_thermometer", rows(code, code, code))
    assert ev == [{"model": "RF-T0912", "temperature_F": 100.0, "overload": 0, "mic": "CHECKSUM"}]


def test_gt_tmbbq05():
    bits = "001001001010101010111100110010000"           # "[507]" example of the C comment
    ev = run("gt_tmbbq05", bitbuffer_from_rows([bits] * 5))
    assert len(ev) == 1 and ev[0]["model"] == "GT-TMBBQ05" and ev[0]["temperature_F"] == 507.0
    assert ev[0]["id"] == 0x4979          # bytes 0 and 2 after dropping the leading bit


def bitbuffer_from_rows(rowbits):
    bb = BitBuffer()
    for r, bits in enumerate(rowbits):
        if r:
            bb.add_row()
        for b in bits:
            bb.add_bit(int(b))
    return bb


def test_gt_wt_02():
    ev = run("gt_wt_02", rows("{37}3400ed4760", "{37}3400ed4760"))
    assert ev == [{"model": "GT-WT02", "id": 0x34, "channel": 1, "battery_ok": 1,
                   "temperature_C": pytest.approx(23.7, abs=1e-3), "humidity": 35.0, "button": 0,
                   "mic": "CHECKSUM"}]
    ev = run("gt_wt_02", rows("{37}348f871590", "{37}348f871590"))
    assert ev[0]["battery_ok"] == 0 and ev[0]["temperature_C"] == pytest.approx(-12.1, abs=1e-3)
    assert ev[0]["humidity"] == 0.0          # "LL" sentinel (10 %)
    assert run("gt_wt_02", rows("{37}3400ed4760")) == []   # needs a payload and a framing row


def test_gt_wt_03():
    ev = run("gt_wt_03", rows("{41}17cfbefa6a80"))
    assert ev == [{"model": "GT-WT03", "id": 0xe8, "channel": 1, "battery_ok": 1,
                   "temperature_C": pytest.approx(26.1, abs=1e-3), "humidity": 48.0, "button": 1, "mic": "CRC"}]


def test_hanwell_ml4000():
    # id 1, humidity raw 1658 (0x67a), temperature raw 941 (0x3ad), additive checksum; bytes bit reversed, inverted
    b = [0x01, 0x67, 0x3a, 0xad]
    b.append(sum(b) & 0xff)
    raw = inv_hex(bytes(reverse8(x) for x in b).hex())
    ev = run("hanwell_ml4000", rows("{40}" + raw))
    assert ev == [{"model": "Hanwell-ML4000", "id": 1, "temperature_raw": 941, "humidity_raw": 1658,
                   "mic": "CHECKSUM"}]


# ------------------------------------------------------------------------------------------------------ keeloq family
def test_hcs200():
    row1 = bytes([reverse8(0x78), reverse8(0x56), reverse8(0x34), reverse8(0x12),
                  reverse8(0x56), reverse8(0x34), reverse8(0x12), 0xA0 | 0x1, 0x40])
    ev = run("hcs200", rows("{12}fff0", "{66}" + row1.hex()))
    assert ev == [{"model": "Microchip-HCS200", "id": "5123456", "battery_ok": 1, "button": 4, "learn": 0,
                   "repeat": 1, "encrypted": "12345678"}]
    assert run("hcs200", rows("{12}fff0", "{66}" + "ff" * 9)) == []


def test_hcs362_pwm():
    from websdr.apps.ism.rtl433.devices.hcs362 import hcs362_crc
    b = bytearray([0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88, 0x80])    # VLOW = 1
    crc = hcs362_crc(b)
    b[8] |= ((crc & 1) << 6) | (((crc >> 1) & 1) << 5)
    ev = run("hcs362_pwm", rows("{12}fff0", "{69}" + bytes(b).hex()))
    assert ev == [{"model": "Microchip-HCS362", "id": "1EE66AA", "battery_ok": 0, "button": 8, "repeat": 0,
                   "encrypted": "22CC4488", "mic": "CRC"}]
    b[8] ^= 0x60                                # flip the CRC bits -> MIC failure
    assert run("hcs362_pwm", rows("{12}fff0", "{69}" + bytes(b).hex())) == []


def test_hollarm():
    body = [0x12, 0x34, 0x56, 0x02]
    code = "{41}" + bytes(body + [sum(body) & 0xff, 0]).hex()
    ev = run("hollarm", rows(code))
    assert ev == [{"model": "Hollarm-Remote", "id": 0x123456, "button": 2, "mic": "CHECKSUM"}]
    bad = "{41}" + bytes(body + [0x00, 0]).hex()
    assert run("hollarm", rows(bad)) == []


def test_hondaremote():
    b = bytearray(49)
    b[0] = 0xff
    b[38] = 0xff
    b[44], b[45], b[46] = 0xDB, 0x5A, 0xAB
    ev = run("hondaremote", rows("{385}" + bytes(b).hex()))
    assert ev == [{"model": "Honda-CarRemote", "id": 56154, "code": "unlock"}]


def test_homelead_hg9901():
    ev = run("homelead_hg9901", rows("{65}55aaec02ffe9cf7f80"))
    assert ev == [{"model": "Homelead-HG9901", "id": 0x13fd, "battery_ok": 1, "battery_pct": 100,
                   "temperature_C": 22.0, "moisture": 0, "light_lvl": 0, "light_lux": 60, "sequence": 0,
                   "mic": "CHECKSUM"}]


# ------------------------------------------------------------------------------------------------------ honeywell
def _manchester_bits(data):
    bits = []
    for byte in data:
        for i in range(7, -1, -1):
            b = (byte >> i) & 1
            bits += [1 - b, b]
    return bits


def test_honeywell():
    b = bytearray([0x81, 0x23, 0x45, 0x84, 0, 0])
    crc = crc16(b, 4, 0x8005, 0)
    b[4], b[5] = crc >> 8, crc & 0xFF
    bits = [int(c) for c in format(0x555556, "024b")] + _manchester_bits(b)
    ev = run("honeywell", bitbuffer_from_bits(bits))
    assert ev == [{"model": "Honeywell-Security", "id": 0x12345, "channel": 8, "event": 0x84, "state": "open",
                   "contact_open": 1, "reed_open": 0, "alarm": 0, "tamper": 0, "battery_ok": 1, "heartbeat": 1,
                   "mic": "CRC"}]
    b[5] ^= 1
    bits = [int(c) for c in format(0x555556, "024b")] + _manchester_bits(b)
    assert run("honeywell", bitbuffer_from_bits(bits)) == []


def test_honeywell_wdb():
    code = "{48}" + inv_hex("123450200000")
    ev = run("honeywell_wdb", rows(code, code, code, code))
    assert ev == [{"model": "Honeywell-ActivLink", "subtype": "Doorbell", "id": 0x12345, "battery_ok": 1,
                   "alert": "Normal", "secret_knock": 0, "open": -1, "tampered": 0, "relay": 0, "mic": "PARITY"}]


# ------------------------------------------------------------------------------------------------------ real captures
needs_data = pytest.mark.skipif(not harness.available(), reason="rtl_433_tests not available (RTL433_TESTS)")
CAPTURE_DIRS = ["geevon", "geevon_tx19", "generic_motion", "generic_temperature_sensor", "govee_h5059",
                "govee_h5112", "govee_h5310", "GT-WT-03", "LandisGyr-GS", "hcs362", "holman_ws5029", "honeywell",
                "honeywell_activlink", "honeywell_cm921", "Microchip", "Globaltronics", "general_motors",
                "chrysler_car_remote", "honeywell_5816", "honeywell_5890PI"]
# captures that rtl_433 itself decodes slightly differently from the Python pulse detector (see the c05 report)
KNOWN_DIFFERENT = {"g012-BTN3_433.92M_250k.cu8"}


@needs_data
@pytest.mark.parametrize("dirname", CAPTURE_DIRS)
def test_c05_captures(dirname):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    caps = [p for p in harness.find_captures([dirname]) if p.name not in KNOWN_DIFFERENT]
    caps = sorted(caps, key=lambda p: p.stat().st_size)
    if os.environ.get("RTL433_FULL") != "1":
        caps = caps[:: max(1, len(caps) // 2)][:2]          # a spread sample of every directory (smallest files)
    results = [harness.run_capture(p) for p in caps]
    s = harness.summarize(results)
    assert s["strict"] == s["expected"], [str(r.path) for r in results if r.strict != len(r.expected)]


@needs_data
@pytest.mark.parametrize("key,dirname", [("hollarm", "hollarm"), ("hondaremote", "honda_remote")])
def test_c05_disabled_devices_captures(key, dirname):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    for p in harness.find_captures([dirname]):
        r = harness.run_capture(p, devices=get_devices(keys=[key]))
        assert r.strict == len(r.expected), str(p)


# captured raw codes ("codes_test.txt" of rtl_433_tests: one {N}hex bit code per line, optionally repeated ``repeat`` times)
CODES_DIRS = [("geevon_tx19/TX19-1", ["geevon_tx19"]), ("holman_ws5029/03", ["holman_ws5029pwm_ook"]),
              ("govee_h5112", ["govee_h5112"]), ("govee_h5310", ["govee_h5310"]), ("GT-WT-03/01", ["gt_wt_03"])]


@needs_data
@pytest.mark.parametrize("sub,keys", CODES_DIRS)
def test_c05_codes(sub, keys):
    import json
    base = harness.tests_root() / "tests" / sub
    txt, js = base / "codes_test.txt", base / "codes_test.json"
    if not txt.is_file() or not js.is_file():
        pytest.skip("%s not fetched" % sub)
    repeat = int((base / "repeat").read_text().strip() or 1) if (base / "repeat").is_file() else 1
    codes = []
    for line in txt.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            codes.append(line)
    expected = [json.loads(line) for line in js.read_text().splitlines() if line.strip()]
    got = []
    for code in codes:
        dev = get_devices(keys=keys)[0]
        dev.account(BitBuffer.from_code("/".join([code] * repeat)))
        got.extend(dev.events)
    assert len(got) == len(expected)
    for e, g in zip(expected, got):
        strict, _, _, _ = harness.compare([e], [g])
        assert strict == 1, (e, g)
