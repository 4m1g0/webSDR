"""Tests of the rtl_433 ports of chunk c11 (wallarge_cltx001 ... yale_hsa): unit tests on frames built from the
protocol descriptions / example data in the C sources, plus validation against the real rtl_433_tests captures
(skipped when the data is not available, see ``tests/rtl433_harness.py``)."""
import os

import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import BitBuffer, get_devices, registry
from websdr.apps.ism.rtl433.bit_util import add_bytes, crc4, crc8, crc16, crc16lsb, parity8

registry.STRICT = True


def run(key, bitbuffer):
    dev = get_devices(keys=[key])[0]
    ret = dev.account(bitbuffer)
    return ret, dev.events


def code_of(*rows):
    """BitBuffer from rows given as (nbits, bytes)."""
    return BitBuffer.from_code("".join("{%d}%s" % (n, bytes(b).hex()) for n, b in rows))


def test_all_registered():
    keys = {"wallarge_cltx001", "watchman_plus", "watts_thermostat", "watts_vision", "watts_wfht_rf", "waveman",
            "wec2103", "wg_pb12v1", "ws2032", "wssensor", "wt1024", "wt450", "X10_RF", "x10_sec", "yale_hsa"}
    got = {d.key for d in get_devices(keys=keys)}
    assert got == keys


# ---------------------------------------------------------------------------------------------------- wallarge
def wallarge_row(sensor_id, battery_low, test, channel, temp_raw12):
    b = bytearray(7)
    b[0], b[1] = sensor_id >> 8, sensor_id & 0xFF
    b[3] = (battery_low << 7) | (test << 6) | (channel << 4) | ((temp_raw12 >> 8) & 0xF)
    b[4] = temp_raw12 & 0xFF
    p = 0
    for i in range(5):
        if not parity8(b[i]):  # even number of set bits -> bit = 1
            p |= 0x80 >> i
    b[5] = p
    b[6] = add_bytes(b, 5) & 0xFF
    return bytes(~x & 0xFF for x in b)  # rtl_433 sees the inverted data


def test_wallarge_cltx001():
    row = wallarge_row(0x1234, 1, 0, 1, 215 & 0xFFF)
    ret, ev = run("wallarge_cltx001", code_of((1, b"\x80"), (56, row), (56, row)))
    assert ret == 1
    assert ev == [{"model": "WallarGe-CLTX001", "id": 0x1234, "channel": 2, "battery_ok": 0,
                   "temperature_C": pytest.approx(21.5), "mic": "CHECKSUM"}]
    # negative temperature, battery ok, test mode
    row = wallarge_row(0x0102, 0, 1, 0, (-35) & 0xFFF)
    ret, ev = run("wallarge_cltx001", code_of((56, row)))
    assert ret == 1 and ev[0]["temperature_C"] == pytest.approx(-3.5) and ev[0]["test"] == 1
    assert "battery_ok" not in ev[0] and ev[0]["channel"] == 1
    bad = bytearray(row)
    bad[6] ^= 1
    assert run("wallarge_cltx001", code_of((56, bytes(bad))))[0] == 0
    assert run("wallarge_cltx001", code_of((40, row[:5])))[0] == 0


# ------------------------------------------------------------------------------------------------ watchman_plus
def watchman_bits(id_raw, level, batt_low, unknown=0):
    bits = [1] * 12 + [0]

    def put(v, n, lsb_first=False):
        for i in range(n):
            bits.append((v >> i) & 1 if lsb_first else (v >> (n - 1 - i)) & 1)

    put((id_raw >> 16) & 0xFF, 8); bits += [1, 0]
    put((id_raw >> 8) & 0xFF, 8); bits += [1, 0]
    put(id_raw & 0xFF, 8); bits += [1, 0]
    put(level, 4, True)
    put(unknown, 3)
    bits.append(batt_low)
    bits += [1, 0]
    bits += [0] * 11  # complement nibble + tail, not decoded
    return bits


def test_watchman_plus():
    bb = BitBuffer()
    for bit in [0, 0] + watchman_bits(0x123456, 5, 1):
        bb.add_bit(bit)
    ret, ev = run("watchman_plus", bb)
    assert ret == 1
    # 8 octal digits of the reversed 24 bit id, read as decimal digits
    rev = int("{:024b}".format(0x123456)[::-1], 2)
    expected = "".join(str((rev >> (n * 3)) & 7) for n in range(7, -1, -1))
    assert ev == [{"model": "Watchman-Plus", "id": expected, "level": "5", "battery_ok": 0}]
    bb = BitBuffer()
    for bit in watchman_bits(0x000001, 10, 0):
        bb.add_bit(bit)
    ret, ev = run("watchman_plus", bb)
    assert ret == 1 and ev[0]["level"] == "F" and ev[0]["battery_ok"] == 1
    bb = BitBuffer()
    for bit in watchman_bits(0x000001, 12, 0):  # invalid level
        bb.add_bit(bit)
    assert run("watchman_plus", bb)[0] == 0
    assert run("watchman_plus", BitBuffer.from_code("{20}ffff0"))[0] == 0


# ------------------------------------------------------------------------------------------- watts_thermostat
def test_watts_thermostat_example():
    # raw data of the C comment (before inversion), first line
    ret, ev = run("watts_thermostat", BitBuffer.from_code("{54}5ab24971f79994"))
    assert ret == 1
    e = ev[0]
    assert e["model"] == "Watts-WFHTRF" and e["id"] == 28082 and e["pairing"] == 1 and e["flags"] == 1
    assert e["setpoint_C"] == pytest.approx(30.4) and e["mic"] == "CHECKSUM"
    assert run("watts_thermostat", BitBuffer.from_code("{54}5ab24971f79894"))[0] == 0   # bad checksum
    assert run("watts_thermostat", BitBuffer.from_code("{54}5ab24971f79994/{54}5ab24971f79994"))[0] == 0
    assert run("watts_thermostat", BitBuffer.from_code("{50}5ab24971f7999"))[0] == 0


# ------------------------------------------------------------------------------------------------ watts_vision
def watts_vision_frame(length, body_records):
    b = bytearray(length + 3)
    b[0] = length
    b[1:5] = bytes.fromhex("d0374654")
    b[5] = 0xc6
    b[6:10] = bytes.fromhex("0a0b0c0d")
    rec = bytes(body_records)
    assert len(rec) == length - 11
    b[10:10 + len(rec)] = rec
    mdb = crc16lsb(b[1:], length - 2, 0xa001, 0xffff)
    b[length - 1], b[length] = mdb & 0xFF, mdb >> 8
    cms = crc16(b, length + 1, 0x8005, 0xffff)
    b[length + 1], b[length + 2] = cms >> 8, cms & 0xFF
    return bytes(b)


def test_watts_vision_command():
    rec = [0x03, 0x04, 0xdf, 0x01, 0x02, 0x03, 0x04, 0x3b, 0x00]
    frame = watts_vision_frame(0x14, rec)
    pre = bytes.fromhex("aad391d391")
    bits = len(frame) * 8 + 40
    ret, ev = run("watts_vision", code_of((bits, pre + frame)))
    assert ret == 1
    assert ev == [{"model": "Watts-Vision", "id": "d0374654", "dest": "0a0b0c0d", "msg_type": "command",
                   "association_id": 4, "state_raw": "01020304", "flags_raw": 0, "mic": "CRC"}]
    bad = bytearray(frame)
    bad[2] ^= 0x10
    assert run("watts_vision", code_of((bits, pre + bytes(bad))))[0] == 0
    assert run("watts_vision", code_of((bits - 16, (pre + frame)[:-2])))[0] == 0


def test_watts_vision_status():
    # 0x8a setpoint 64.4 F "Reduced/ECO", 0x4b temperature 70.5 F, 0x5e unavailable sentinel, 0x8e range + mode
    rec = [0x8a, 0x02, 0x84, 0x03, 0x4b, 0x02, 0xc1, 0x5e, 0x08, 0x4c, 0x8e, 0x05, 0x1e, 0x03, 0x00, 0x00, 0x00]
    rec = rec[:34 - 11]
    rec += [0x00] * (34 - 11 - len(rec))
    frame = watts_vision_frame(0x22, rec)
    pre = bytes.fromhex("aad391d391")
    ret, ev = run("watts_vision", code_of((len(frame) * 8 + 40, pre + frame)))
    assert ret == 1
    e = ev[0]
    assert e["msg_type"] == "status" and e["setpoint_mode"] == "Reduced/ECO"
    assert e["mode_setpoint_F"] == pytest.approx(64.4) and e["temperature_F"] == pytest.approx(70.5)
    assert "temperature_2_F" not in e
    assert e["setpoint_min_C"] == 5 and e["setpoint_max_C"] == 30 and e["sensor_mode"] == "Air"


# ----------------------------------------------------------------------------------------------- watts_wfht_rf
def test_watts_wfht_rf():
    b = bytearray(16)
    b[0], b[1], b[2], b[3] = 0x0D, 0xFF, 0xFF, 0xFE
    b[4] = 0x03                                   # pairing + heat
    b[5:8] = bytes([0xAB, 0xCD, 0xEF])
    b[8:10] = (215).to_bytes(2, "big")
    b[10:12] = (225).to_bytes(2, "big")
    b[12] = 0x64
    b[13] = crc8(b, 12, 0xE6, 0x00) ^ 0xBE ^ b[12]
    c = crc16(b, 14, 0x8005, 0xFFFF)
    b[14], b[15] = c >> 8, c & 0xFF
    raw = bytes.fromhex("d391d391") + bytes(b)
    ret, ev = run("watts_wfht_rf", code_of((160, raw)))
    assert ret == 1
    assert ev == [{"model": "Watts-WFHTLCDRF", "id": "AB:CD:EF", "mode": "heat", "pairing": "true",
                   "temperature_C": pytest.approx(21.5), "setpoint_C": pytest.approx(22.5), "call_for_heat": 100,
                   "mic": "CRC"}]
    bad = bytearray(raw)
    bad[-1] ^= 1
    assert run("watts_wfht_rf", code_of((160, bytes(bad))))[0] == 0


# ----------------------------------------------------------------------------------------------------- waveman
def waveman_row(n0, n1, n2):
    out = bytearray()
    for n in (n0, n1, n2):
        v = 0xAA
        for j in range(4):
            if not (n >> j) & 1:
                v |= 0x80 >> (2 * j + 1)
        out.append(v)
    out.append(0x80)
    return bytes(out)


def test_waveman():
    ret, ev = run("waveman", code_of((25, waveman_row(2, 5, 0xe))))
    assert ret == 1
    assert ev == [{"model": "Waveman-Switch", "id": "C", "channel": 2, "button": 2, "state": "ON"}]
    ret, ev = run("waveman", code_of((25, waveman_row(0, 0, 0x6))))
    assert ev[0]["state"] == "OFF" and ev[0]["id"] == "A" and ev[0]["channel"] == 1 and ev[0]["button"] == 1
    assert run("waveman", code_of((25, waveman_row(0, 0, 0x7))))[0] == 0      # implausible state
    assert run("waveman", code_of((25, b"\xff\xff\xff\x80")))[0] == 0
    assert run("waveman", code_of((24, waveman_row(0, 0, 0xe)[:3])))[0] == 0


# ----------------------------------------------------------------------------------------------------- wec2103
def wec2103_row(dev_id, flags, temp_raw, hum, channel):
    b = bytearray(5)
    b[0] = dev_id
    b[2] = temp_raw >> 4
    b[3] = ((temp_raw & 0xF) << 4) | (hum // 10)
    b[4] = ((hum % 10) << 4) | channel
    tmp = bytearray(b)
    tmp[1] = flags | ((b[4] & 0x0F) << 4)
    crc = crc4(tmp, 4, 3, 0) ^ (b[4] >> 4)
    b[1] = (crc << 4) | flags
    return bytes(b)


def test_wec2103():
    row = wec2103_row(0xf2, 0x8, 0x6bc, 59, 1)
    bb = code_of((1, b"\x80"), (42, row + b"\x80"), (42, row + b"\x80"), (42, row + b"\x80"), (42, row + b"\x80"),
                 (1, b"\x80"))
    ret, ev = run("wec2103", bb)
    assert ret == 1
    assert ev == [{"model": "WEC-2103", "id": 0xf2, "channel": 1, "battery_ok": 1, "button": 1,
                   "temperature_F": pytest.approx(82.4, abs=1e-3), "humidity": 59, "flags": 8, "mic": "CRC"}]
    bad = bytearray(row)
    bad[1] ^= 0x10
    bb = code_of((1, b"\x80"), (42, row + b"\x80"), (42, row + b"\x80"), (42, bytes(bad) + b"\x80"),
                 (42, row + b"\x80"), (1, b"\x80"))
    assert run("wec2103", bb)[0] == 0
    assert run("wec2103", code_of((42, row + b"\x80")))[0] == 0


# --------------------------------------------------------------------------------------------------- wg_pb12v1
def test_wg_pb12v1():
    b = bytearray([0xFF, 0x32, 0x5D, 0x07, 0xFF, 0])
    b[5] = crc8(b[1:], 4, 0x31, 0)
    ret, ev = run("wg_pb12v1", code_of((48, bytes(b))))
    assert ret == 1
    assert ev == [{"model": "WG-PB12V1", "id": 7, "temperature_C": pytest.approx(20.5), "mic": "CRC"}]
    b[5] ^= 1
    assert run("wg_pb12v1", code_of((48, bytes(b))))[0] == 0


# ----------------------------------------------------------------------------------------------------- ws2032
def test_ws2032():
    b = bytearray(14)
    b[0] = 0xF5
    b[1], b[2] = 0x12, 0x34
    b[3] = 0x01                  # battery low
    b[4] = 0x38                  # dir 3, negative temperature
    b[5] = 0x7B                  # 12.3 C -> -12.3
    b[6] = 55
    b[7], b[8] = 10, 20
    b[9:12] = (1234).to_bytes(3, "big")
    b[12] = add_bytes(b, 12) & 0xFF
    b[13] = crc8(b, 13, 0x31, 0x00)
    raw = bytes(~x & 0xFF for x in b)
    ret, ev = run("ws2032", code_of((113, raw + b"\x80"), (113, raw + b"\x80"), (113, raw + b"\x80")))
    assert ret == 1
    e = ev[0]
    assert e["model"] == "WS2032" and e["id"] == 0x1234 and e["battery_ok"] == 0
    assert e["temperature_C"] == pytest.approx(-12.3) and e["humidity"] == 55
    assert e["wind_dir_deg"] == pytest.approx(67.5)
    assert e["wind_avg_km_h"] == pytest.approx(10 * 0.43 * 3.6, abs=1e-3)
    assert e["wind_max_km_h"] == pytest.approx(20 * 0.43 * 3.6, abs=1e-3)
    assert e["rain"] == 1234 and e["flags"] == 0 and e["mic"] == "CRC"
    assert run("ws2032", code_of((113, raw + b"\x80")))[0] == 0


# ---------------------------------------------------------------------------------------------------- wssensor
def test_wssensor():
    # 21.6 C -> 216 = 0x0d8, <<4 ; battery ok, startup 0, channel 2 (value 1)
    row = bytes([0x0D, 0x80 | 0x08 | 0x01, 0x42])
    ret, ev = run("wssensor", code_of(*[(24, row)] * 5))
    assert ret == 1
    assert ev == [{"model": "Hyundai-WS", "id": 0x42, "channel": 2, "battery_ok": 1,
                   "temperature_C": pytest.approx(21.6), "button": 0}]
    ret, ev = run("wssensor", code_of(*[(24, bytes([0xFE, 0xC4 | 0x08, 0x01]))] * 5))     # -2.0 C, startup
    assert ev[0]["temperature_C"] == pytest.approx(-2.0) and ev[0]["button"] == 1
    assert run("wssensor", code_of(*[(24, b"\x00\x00\x00")] * 5))[0] == 0


# ---------------------------------------------------------------------------------------------------- wt0124
def test_wt0124_example():
    # example of the C comment: 5e ba 9a 9f e1 34 + stop bit, row 0 is the preamble
    ret, ev = run("wt1024", BitBuffer.from_code("{8}ff{49}5eba9a9fe1348"))
    assert ret == 1
    assert ev == [{"model": "WT0124-Pool", "id": 0xEA, "channel": 1, "temperature_C": pytest.approx(26.6),
                   "mic": "CHECKSUM"}]
    assert run("wt1024", BitBuffer.from_code("{8}ff{49}5eba9a9fe1358"))[0] == 0


# ------------------------------------------------------------------------------------------------------ wt450
def test_wt450_example():
    # 1100 0001 | 0011 0011 | 1000 0011 | 1011 0011 | 0001 (the C comment) with the parity nibble made valid
    ret, ev = run("wt450", BitBuffer.from_code("{36}c13383b310"))
    assert ret == 1
    assert ev == [{"model": "WT450-TH", "id": 1, "channel": 1, "battery_ok": 1,
                   "temperature_C": pytest.approx(9.1875), "humidity": 56, "seq": 0}]
    assert run("wt450", BitBuffer.from_code("{36}c13383b330"))[0] == 0          # parity
    assert run("wt450", BitBuffer.from_code("{36}d13383b310"))[0] == 0          # preamble
    assert run("wt450", BitBuffer.from_code("{35}c13383b310"))[0] == 0          # length


# ---------------------------------------------------------------------------------------------------- x10_rf
def test_x10_rf():
    b = bytes([0x60, ~0x60 & 0xFF, 0x00, 0xFF])
    ret, ev = run("X10_RF", code_of((1, b"\x80"), (32, b)))
    assert ret == 1
    assert ev == [{"model": "X10-RF", "id": 1, "channel": "A", "state": "ON", "data": 0x609f00ff, "mic": "PARITY"}]
    b = bytes([0x60, 0x9F, 0x20, 0xDF])
    assert run("X10_RF", code_of((1, b"\x80"), (32, b)))[1][0]["state"] == "OFF"
    b = bytes([0x60, 0x9F, 0x98, 0x67])
    ret, ev = run("X10_RF", code_of((1, b"\x80"), (32, b)))
    assert ret == 1 and ev[0]["state"] == "DIM" and ev[0]["id"] == 0
    assert run("X10_RF", code_of((1, b"\x80"), (32, bytes([0x60, 0x9F, 0x00, 0xFE]))))[0] == 0
    assert run("X10_RF", code_of((1, b"\x80"), (24, b[:3])))[0] == 0


# --------------------------------------------------------------------------------------------------- x10_sec
def x10_sec_row(b0, code, b4):
    b = bytearray([b0, b0 ^ 0x0F, code, ~code & 0xFF, b4, 0])
    p = b[0] ^ b[1] ^ b[2] ^ b[3] ^ b[4]
    p = (p >> 4) ^ (p & 0xF)
    p = (p >> 2) ^ (p & 0x3)
    p = (p >> 1) ^ (p & 0x1)
    b[5] = 0x80 if p else 0
    return bytes(b)


def test_x10_sec():
    row = x10_sec_row(0x6A, 0x80 | 0x04 | 0x01, 0x55)      # closed, no delay-bit -> delay 0, low battery
    ret, ev = run("x10_sec", code_of((1, b"\x80"), (41, row)))
    assert ret == 1
    assert ev == [{"model": "X10-Security", "id": "6a55", "code": "85", "event": "DOOR/WINDOW CLOSED",
                   "battery_ok": 0, "mic": "CRC"}]
    row = x10_sec_row(0x6A, 0x40, 0x55)                      # open, tamper, delay
    ev = run("x10_sec", code_of((1, b"\x80"), (41, row)))[1]
    assert ev[0]["event"] == "DOOR/WINDOW OPEN" and ev[0]["delay"] == 1 and ev[0]["tamper"] == 1
    assert "battery_ok" not in ev[0]
    ev = run("x10_sec", code_of((1, b"\x80"), (41, x10_sec_row(0x6A, 0x0c, 0x01))))[1]
    assert ev[0]["event"] == "MOTION TRIPPED" and "delay" not in ev[0]
    bad = bytearray(row)
    bad[5] ^= 0x80
    assert run("x10_sec", code_of((1, b"\x80"), (41, bytes(bad))))[0] == 0
    assert run("x10_sec", code_of((41, row)))[0] == 0


# -------------------------------------------------------------------------------------------------- yale_hsa
def yale_rows(msg5):
    msg = bytes(msg5) + bytes([(-sum(msg5)) & 0xFF])
    rows = []
    for i, m in enumerate(msg):
        eom = 0x08 if i == 5 else 0
        v = 0x5000 | (eom << 8) | (m << 3)
        rows.append((13, bytes([v >> 8, v & 0xFF])))
    return rows


def test_yale_hsa():
    rows = yale_rows([0x12, 0x34, 0xac, 0x10, 0x01])
    ret, ev = run("yale_hsa", code_of(*rows))
    assert ret == 1
    assert ev == [{"model": "Yale-HSA", "id": 0x1234, "stype": 0xac, "state": 0x10, "event": 0x01,
                   "mic": "CHECKSUM"}]
    # garbage first, then a full message
    ret, ev = run("yale_hsa", code_of((13, b"\x00\x00"), (13, b"\x58\x00"), *rows))
    assert ret == 1 and ev[0]["id"] == 0x1234
    assert run("yale_hsa", code_of(*rows[:5]))[0] == 0   # fewer than 6 rows
    bad = list(rows)
    bad[2] = (13, b"\x51\x00")
    assert run("yale_hsa", code_of(*bad))[0] == 0


# ------------------------------------------------------------------------------------------------- captures
CAPTURE_DIRS = ["WallarGe", "Watts-WFHTRF", "watts", "watts_thermostat", "watts_vision", "watts_wfht_rf", "waveman",
                "wg_pb12v1", "wssensor", "wt0124", "wt0122_wt0124", "x10", "x10_sec"]


@pytest.mark.parametrize("dirname", CAPTURE_DIRS)
def test_c11_captures(dirname):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    caps = harness.find_captures([dirname])
    if os.environ.get("RTL433_FULL") != "1":
        caps = caps[:: max(1, len(caps) // 6)]
    results = [harness.run_capture(p) for p in caps]
    s = harness.summarize(results)
    assert s["expected"] > 0, s
    assert s["strict"] == s["expected"], [str(r.path) for r in results if r.strict != len(r.expected)]
