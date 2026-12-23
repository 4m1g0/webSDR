"""Tests of the rtl_433 device ports of chunk c07 (malibu_surfband ... power_smart).

Unit tests use frames from the comments of the C sources or frames built from the documented layouts (with the
checksums computed here); the capture test validates against rtl_433_tests (skipped when the data is missing).
"""
import os

import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import BitBuffer, get_devices, registry
from websdr.apps.ism.rtl433.bit_util import crc4, crc8, crc16, lfsr_digest16, reverse8

registry.STRICT = True


def run(key, bb):
    dev = get_devices(keys=[key])[0]
    ret = dev.account(bb)
    return ret, dev.events


def bits_to_bb(bits, syncs=None):
    bb = BitBuffer()
    for ch in bits:
        bb.add_bit(int(ch))
    return bb


def code_of(data: bytes, nbits=None):
    return "{%d}%s" % (nbits if nbits is not None else len(data) * 8, data.hex())


def shifted_row(prefix: bytes, payload: bytes):
    return code_of(prefix + payload)


# -------------------------------------------------------------------------------------------- FSK frames with CRC
def test_malibu_surfband():
    body = bytes([0x08, ord('B'), ord('U'), 0x0a, 0x0a, ord('O'), ord('N'), 0x0a, ord('\r')])
    crc = crc16(body, 9, 0x8005, 0)
    bb = BitBuffer.from_code(code_of(bytes([0xaa] * 5 + [0x2d, 0xd4]) + body + crc.to_bytes(2, "big")))
    ret, ev = run("malibu_surfband", bb)
    assert ret == 1
    assert ev[0] == {"model": "Malibu-SurfBand", "button": 10, "button_name": "Volume Up", "mic": "CRC"}


def test_mcpower_kinetic():
    b = bytes([0x12, 0x34, 0x60 | 0x05, 0x40])
    crc = crc16(b, 4, 0x1021, 0xaa55)
    bb = BitBuffer.from_code(code_of(bytes([0xaa, 0xaa]) + b + crc.to_bytes(2, "big")))
    ret, ev = run("mcpower_kinetic", bb)
    assert ret == 1
    assert ev[0] == {"model": "McPower-Kinetic", "id": 0x1234, "button_left": 1, "button_right": 1, "counter": 5,
                     "flags": 0x40, "mic": "CRC"}


def test_marlec_solar():
    frame = bytearray(1 + 37)
    frame[0] = 37
    frame[3] = 0x22
    frame[6] = 17
    frame[17] = 0xfe
    frame[18] = 0xff            # heating = -2
    frame[25] = 0xCA
    frame[26] = 100             # saved_today
    crc = crc16(frame, 38, 0x8005, 0xffff)
    bb = BitBuffer.from_code(code_of(bytes([0xaa, 0xaa, 0xd3, 0x91, 0xd3, 0x91]) + bytes(frame) +
                                     crc.to_bytes(2, "big")))
    ret, ev = run("marlec_solar", bb)
    assert ret == 1
    e = ev[0]
    assert e["model"] == "Marlec-Solar" and e["boost_time"] == 17 and e["heating"] == -2 and e["saved_today"] == 100
    assert "saved_total" not in e and e["raw"] == bytes(frame[1:38]).hex() and e["mic"] == "CRC"


def test_netatmo_thw_th_data_and_status():
    data = bytes.fromhex("19015a91027dad570d00000000000000003500000000760001586" "93c")   # C comment example
    bb = BitBuffer.from_code(code_of(bytes([0xaa, 0xaa, 0xe7, 0x12]) + data))
    ret, ev = run("netatmo_thw", bb)
    assert ret == 1
    assert ev[0] == {"model": "NetAtmo-TH", "id": 0x015a9102, "battery_mV": 6830, "signal_dB": -83,
                     "temperature_C": pytest.approx(11.8, abs=1e-3), "humidity": 88, "mic": "CRC"}
    status = bytes.fromhex("06015a91027dade52a")
    bb = BitBuffer.from_code(code_of(bytes([0xaa, 0xaa, 0xe7, 0x12]) + status))
    ret, ev = run("netatmo_thw", bb)
    assert ret == 1 and ev[0]["model"] == "NetAtmo-TH" and ev[0]["signal_dB"] == -83 and "temperature_C" not in ev[0]


def test_netatmo_thw_wind():
    data = bytes.fromhex("31015a910300bf161800000000000000001b000000000000022900e4ffd2fff0ff118e1f2a008e1f2a0067ae2900"
                         "c4af2900a152")
    bb = BitBuffer.from_code(code_of(bytes([0xaa, 0xaa, 0xe7, 0x12]) + data))
    ret, ev = run("netatmo_thw", bb)
    assert ret == 1
    e = ev[0]
    assert e["model"] == "NetAtmo-Wind" and e["signal_dB"] == -65 and e["battery_mV"] == 6166
    assert (e["raw_a_315"], e["raw_b_315"], e["raw_c_045"], e["raw_d_045"]) == (41, -28, -46, -16)
    assert e["wind_dir_deg"] == 236 and e["wind_spd_km_h"] == pytest.approx(3.167, abs=1e-3)


def test_mueller_hotrod():
    body = bytes.fromhex("0102030400123450")[:8]            # id 01020304, volume BCD 0012345, flag 0
    b = body + bytes([crc8(body, 8, 0x07, 0x00) ^ 0x55])
    bb = BitBuffer.from_code(code_of(bytes([0xaa, 0xaa, 0xaa, 0xfe, 0xb1, 0x00]) + b + b"\x00"))
    ret, ev = run("mueller_hotrod", bb)
    assert ret == 1
    assert ev[0] == {"model": "Mueller-HotRod", "id": "01020304", "volume_gal": 12345, "flag": 0, "mic": "CRC"}


def test_maverick_xr30_and_xr50():
    # XR-30: digest over the 3 data bytes
    flags, t1, t2 = 5, 600, 0x1ff
    d = bytes([(flags << 4) | (t1 >> 6), ((t1 & 0x3f) << 2) | (t2 >> 8), t2 & 0xff])
    digest = 0x1234
    chk = lfsr_digest16(d, 3, 0x8810, 0x0d42)
    tail = (digest).to_bytes(2, "big")
    raw = bytes([0xaa, 0xaa, 0xaa, 0xaa, 0xd3, 0x91, 0xd3, 0x91]) + d + tail      # first byte: the unshifted start
    bb = BitBuffer.from_code(code_of(raw, 104))
    ret, ev = run("maverick_xr30", bb)
    assert ret == 1
    assert ev[0]["status"] == "init" and ev[0]["temperature_1_C"] == 600 - 532 and ev[0]["id"] == chk ^ digest

    # XR-50: 4 probes, probe 2 without temperature
    probes = bytearray()
    for flags, temp, high, low in [(0xc, 700, 800, 600), (0xf, 0, 0, 0), (0xd, 1200, 900, 500), (0xc, 520, 1000, 400)]:
        probes += bytes([(flags << 4) | (temp >> 8), temp & 0xff, high >> 4, ((high & 0xf) << 4) | (low >> 8),
                         low & 0xff])
    msg = bytes([0x08, 0x06]) + bytes(probes)
    msg += bytes([crc8(msg, 22, 0x31, 0x00)])
    bb = BitBuffer.from_code(code_of(bytes([0xaa] * 4 + [0xd2, 0xaa, 0x2d, 0xd4]) + msg + b"\x00"))
    ret, ev = run("maverick_xr50", bb)
    assert ret == 1
    e = ev[0]
    assert e["id"] == 0x0806 and e["temperature_1_C"] == pytest.approx(20.0) and "temperature_2_C" not in e
    assert e["setpoint_high_3_C"] == pytest.approx(40.0) and e["setpoint_low_4_C"] == pytest.approx(-10.0)
    assert e["probe_3_flags"] == 0xd and e["mic"] == "CRC"


# ------------------------------------------------------------------------------------------------- OOK devices
def test_maverick_et73():
    bb = BitBuffer.from_code("".join("{48}680001" "0b90fc" for _ in range(3)))
    ret, ev = run("maverick_et73", bb)
    assert ret == 1
    assert ev[0] == {"model": "Maverick-ET73", "id": 0x68, "temperature_1_C": pytest.approx(0.0),
                     "temperature_2_C": pytest.approx(26.7, abs=1e-3)}


def test_martec_mplcd():
    # 22 bits: 1000 IIII DDDDDDD SS U CCCC; the decoder reads 21 bits from bit 1 and sums the first 4 nibbles
    head = "1000" + format(0b1010, "04b") + format(41, "07b") + format(2, "02b") + "0"
    b21 = (head[1:] + "0" * 3).ljust(24, "0")
    by = [int(b21[i * 8:(i + 1) * 8], 2) for i in range(2)]
    cks = sum((x >> 4) + (x & 0xf) for x in by) & 0xf
    row = head + format(cks, "04b")
    assert len(row) == 22
    bb = BitBuffer.from_rows([row, row])
    ret, ev = run("martec_mplcd", bb)
    assert ret == 1
    assert ev[0] == {"model": "Martec-MPLCD", "id": 10, "dimmer": 1, "speed": "medium", "mic": "CHECKSUM"}


def test_markisol():
    buf = [0x12, 0x34, 0x25, 0x11]
    buf.append((1 - sum(buf)) & 0xff)
    raw = bytes(reverse8(~x & 0xff) for x in buf)        # inverse of the decoder: ~reverse8(x)
    bits = "1" + "".join(format(x, "08b") for x in raw)  # one spurious leading bit
    bb = bits_to_bb(bits)
    ret, ev = run("markisol", bb)
    assert ret == 1
    assert ev[0]["model"] == "Markisol" and ev[0]["id"] == 0x1234 and ev[0]["channel"] == 5
    assert ev[0]["zone"] == 2 and ev[0]["control"] == "? (2)" and ev[0]["mic"] == "CHECKSUM"


def test_mebus433():
    rows = [b"\x00"] + [b"\x00" * 5] * 12
    rows[1] = bytes([0x21, 0x31, 0x0a, 0xf4, 0x30])       # address 1, channel 4, 26.6 C, humidity byte
    rows[5] = bytes([0x00, 0x00, 0x00, 0xf4, 0x00])
    rows[12] = bytes([0, 0, 0, 0, 0x30])
    ret, ev = run("mebus433", BitBuffer.from_rows(rows))
    assert ret == 1
    assert ev[0] == {"model": "Mebus-433", "id": 1, "channel": 4, "battery_ok": 0, "unknown1": 0, "unknown2": 15,
                     "temperature_C": pytest.approx(26.6, abs=1e-3), "humidity": 67}


def test_megacode_documented_encoding():
    # C comment example: raw 8DF78A (facility 1, id 48881, button 2); each of the 24 frames is 6 bits wide with one
    # pulse bit in its first half (0) or second half (1); the decoder maps bit i of the row to frame (i + 4) / 6
    raw = 0x8DF78A
    bits = ["0"] * 144
    for k in range(24):
        r = 4 if (raw >> (23 - k)) & 1 else 1
        bits[6 * k - 4 + r] = "1"
    assert "".join(bits).startswith("1001")                 # the start of the comment's bit string
    ret, ev = run("megacode", bits_to_bb("".join(bits)))
    assert ret == 1
    assert ev[0] == {"model": "Megacode-Remote", "id": 48881, "raw": 0x8DF78A, "facility": 1, "button": 2}


def test_nexa_and_newkaku_reject_without_sync():
    for key in ("nexa", "newkaku"):
        bb = BitBuffer.from_code("{64}0123456789abcdef")
        ret, ev = run(key, bb)
        assert ret == 0 and not ev


def test_nice_flor_s_comment_example():
    bb = BitBuffer.from_code("{52} 0xe7a760b94372e {0}")
    ret, ev = run("nice_flor_s", bb)
    assert ret == 1
    # The C comment shows the output of an older version without the rolling-code "decrypt" (serial 56bc8d1, code 89f4);
    # serial and code below are the output of the line-by-line port of the current pl_reverse().
    assert ev[0] == {"model": "Nice-FlorS", "button": 1, "serial": 87791745, "code": 1139, "count": 6}


def test_paradox_magellan_comment_example():
    bb = BitBuffer.from_code("{16}ffff{32}37ae4828")
    bb.syncs_before_row[1] = 1
    ret, ev = run("paradox_magellan", bb)
    assert ret == 1
    assert ev[0]["id"] == 0x75ec and ev[0]["event"] == 0x12 and ev[0]["subtype"] == "door"
    assert ev[0]["tamper"] == 1 and ev[0]["alarm"] == 0


def test_philips_aj7010_comment_example():
    row = bytes(~x & 0xff for x in bytes([0x00, 0x45, 0x22, 0x29, 0x4e]))      # decoder inverts the row
    bb = BitBuffer.from_code(code_of(row))
    ret, ev = run("philips_aj7010", bb)
    assert ret == 1
    assert ev[0]["channel"] == 2 and ev[0]["temperature_C"] == pytest.approx((0x2922 / 353.0) - 9.2, abs=1e-3)


def test_opus_xt300():
    b = bytearray([0xff, 0x55, 60, 40 + 21, 0xff])
    b.append(sum(b[1:5]) & 0xff)
    bb = BitBuffer.from_code(code_of(bytes(b)))
    ret, ev = run("opus_xt300", bb)
    assert ret == 1
    assert ev[0] == {"model": "Opus-XT300", "channel": 1, "temperature_C": 21.0, "moisture": 60, "mic": "CHECKSUM"}


def test_omni_formats():
    def msg(data9):
        return data9 + bytes([crc8(data9, 9, 0x97, 0xaa)])
    d0 = bytes([0x03, 0x01, 0x2c, 0, 0, 0, 0, 0, 0x32])                   # fmt 0, id 3, 0x12c >> 4 = 18 -> 1.8 C, 3.50 V
    row = code_of(msg(d0))
    ret, ev = run("omni", BitBuffer.from_code(row + row))
    assert ret == 1
    assert ev[0]["id"] == 3 and ev[0]["channel"] == 0 and ev[0]["temperature_C"] == pytest.approx(1.8, abs=1e-6)
    assert ev[0]["voltage_V"] == pytest.approx(3.5, abs=1e-6) and ev[0]["payload"] == d0[1:9].hex()
    d1 = bytes([0x15, 0x01, 0x20, 0xc8, 55, 40, 0x27, 0x10, 0x14])        # fmt 1, id 5, 1000.0 hPa
    row = code_of(msg(d1))
    ret, ev = run("omni", BitBuffer.from_code(row + row))
    assert ret == 1 and ev[0]["pressure_hPa"] == pytest.approx(1000.0, abs=1e-3) and ev[0]["humidity"] == 55.0
    assert ev[0]["temperature_2_C"] == pytest.approx(20.0, abs=1e-6) and ev[0]["light_pct"] == 40.0


def test_olympia_9571():
    b = bytearray([0x4d, 0xdf, 0x3b, 0x86, 0x08, 0])        # contact, open, ID 4ddf3b
    b[4] = 0x01 | (0x4 << 1)
    b[5] = sum(b[:5]) & 0xff
    bb = BitBuffer.from_code(code_of(bytes([0xaa, 0x2d, 0xd4]) + bytes(b)))
    ret, ev = run("olympia_9571", bb)
    assert ret == 1
    assert ev[0] == {"model": "Olympia-9571", "subtype": "Contact", "id": 0x4ddf3b, "state": "open", "battery_ok": 1,
                     "mic": "CHECKSUM"}


def test_power_smart_roundtrip():
    # b1 = K(hi) CCCCCC D(msb), b2 = D(7 low bits) K(lo); button 2 (Up), channel 0x15
    b1, b2, y = 0xaa, 0x84, 0x77
    w = ~(y + 1) & 0xff
    msg = bytes([0xfd, b1, b2, y, 0xaa, b1 ^ 0xff, b2 ^ 0xff, w])
    row = "".join("10" if bit == "1" else "01" for byte in msg for bit in format(byte, "08b"))   # 1 = 10
    assert row.startswith(format(0xaaa6, "016b"))
    ret, ev = run("power_smart", bits_to_bb(row))
    assert ret == 1
    assert ev[0] == {"model": "PowerSmart-Remote", "id": ((((b1 & 0x7f) << 7) | (b2 >> 1)) << 8) | y, "channel": 0x15,
                     "button": 2, "control": "Up", "mic": "CHECKSUM"}


def test_nidec_rejects_short():
    bb = BitBuffer.from_code("{64}ffffffffffffffff")
    ret, ev = run("nidec_car_remote", bb)
    assert ret == 0 and not ev


def test_oil_standard_rejects_without_preamble():
    for key in ("oil_standard", "oil_standard_ask", "oil_smart", "oil_watchman", "oil_watchman_advanced"):
        ret, ev = run(key, BitBuffer.from_code("{128}00000000000000000000000000000000"))
        assert ret == 0 and not ev


def test_opel_mokka_comment_example():
    one = "1" + "10000110010" + "11010" + "0000010100011111101001100000010100101011001000011100100101010110" + "1"
    bits = "0" * 89 + one + "0" * 15 + one
    assert len(bits) == 268
    ret, ev = run("opel_mokka", bits_to_bb(bits))
    assert ret == 1
    # the C source extracts the code at bit 90 + 17 (one bit after the end of the 5 bit type field)
    assert ev[0] == {"model": "Opel-Mokka", "id": 0b10000110010, "event": 26, "code": "%016x" % int(bits[107:171], 2)}


def test_registered_keys_and_flags():
    keys = {d.key: d for d in get_devices(disabled=3)}
    for k in ("malibu_surfband", "markisol", "marlec_solar", "martec_mplcd", "maverick_et73", "maverick_et73x",
              "maverick_xr30", "maverick_xr50", "mcpower_kinetic", "mebus433", "megacode", "six_sc_two_car_remote",
              "missil_ml0757", "mueller_hotrod", "neptune_r900", "neptune_r900bcd", "netatmo_thw", "new_template",
              "newkaku", "nexa", "nice_flor_s", "nidec_car_remote", "norgo", "oil_smart", "oil_standard",
              "oil_standard_ask", "oil_watchman", "oil_watchman_advanced", "olympia_9571", "omni", "opel_mokka",
              "opus_xt300", "oregon_scientific_sl109h", "oregon_scientific_wmr500", "oria_wa150km", "paradox_magellan",
              "philips_aj3650", "philips_aj7010", "power_smart"):
        assert k in keys, k
    assert keys["markisol"].disabled == 1 and keys["new_template"].disabled == 3 and keys["marlec_solar"].priority == 10
    assert keys["neptune_r900bcd"].disabled == 1 and keys["oria_wa150km"].priority == 10


# -------------------------------------------------------------------------------------- real captures
needs_data = pytest.mark.skipif(not harness.available(), reason="rtl_433_tests not available (RTL433_TESTS)")
C07_DIRS = ["6sc2", "malibu", "martec", "maverick_et-73", "maverick_et733", "mcpower_kinetic", "mebus_te204nl",
            "missil_ml0757", "netatmo_thw", "newkaku", "nexa_LMST-606", "nice_flo", "nidec", "NGE101", "Neptune-R900",
            "Neptune-R900BCD", "r900", "Oregon-WMR500", "Opus-XT300", "Philips-AJ7010", "philips", "oil_smart",
            "oil_standard", "oil_watchman", "oil_watchman_sonic_advanced", "olympia", "omni", "oria_wa150km",
            "paradox_magellan", "power_smart", "linear"]


DISABLED_DEVICES = {"nidec": ["nidec_car_remote"], "Neptune-R900BCD": ["neptune_r900bcd"]}


@needs_data
@pytest.mark.parametrize("dirname", C07_DIRS)
def test_c07_captures(dirname):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    caps = harness.find_captures([dirname])
    if os.environ.get("RTL433_FULL") != "1":
        caps = caps[:: max(1, -(-len(caps) // 3))]        # a spread sample (about 3) of every directory
    keys = DISABLED_DEVICES.get(dirname)                  # devices that are off by default are selected explicitly
    results = [harness.run_capture(p, devices=get_devices(keys=keys) if keys else None) for p in caps]
    bad = [str(r.path) for r in results if r.strict != len(r.expected)]
    assert not bad, bad
