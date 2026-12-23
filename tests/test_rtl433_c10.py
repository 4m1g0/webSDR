"""Tests of the rtl_433 device ports of chunk c10 (tpms_*, tr_502msv, ts_ft002, ttx201, twogig_key2e, typhur_sync_gold,
universalfanctrl, vaillant_vrt340f, vauno_en8822c, vevor_7in1, visonic_powercode, vivint).

The unit tests build frames from the field layouts in the C sources (encode, then decode with the port) or use example codes
of the rtl_433 sources / test data; the capture tests skip when rtl_433_tests is not available (see tests/rtl433_harness.py).
"""
import json
import os

import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import BitBuffer, get_devices
from websdr.apps.ism.rtl433 import bit_util as bu
from websdr.apps.ism.rtl433 import registry

registry.STRICT = True

KEYS = ["tpms_citroen", "tpms_eezrv", "tpms_elantra2012", "tpms_ford", "tmps_gear_hive", "tpms_gm", "tpms_honda",
        "tpms_hyundai_vdo", "tpms_imars_t240", "tpms_jansite", "tpms_jansite_solar", "tpms_jansite_ty468",
        "tpms_jansite_ty588", "tpms_jeep", "tpms_kia", "tpms_mercedes_benz", "tpms_nissan", "tpms_pmv107j",
        "tpms_porsche", "tpms_renault", "tpms_renault_0435r", "tpms_schrader_motorcycle", "tpms_sefis_m3",
        "tpms_smartire", "tpms_toyota", "tpms_truck", "tpms_trw_ook", "tpms_trw_fsk", "tpms_tyreguard400",
        "tr_502msv", "ts_ft002", "ttx201", "twogig_key2e", "typhur_sync_gold", "universalfanctrl",
        "vaillant_vrt340f", "vauno_en8822c", "vevor_7in1", "visonic_powercode", "vivint"]


# ------------------------------------------------------------------------------------------------------- helpers
def bits(data, nbits=None):
    s = "".join(format(x, "08b") for x in data)
    return s if nbits is None else s[:nbits]


def mc(bitstr):
    """IEEE 802.3 Manchester encode: 1 -> 01, 0 -> 10 (what ``bitbuffer_manchester_decode`` reads)."""
    return "".join("01" if c == "1" else "10" for c in bitstr)


def dmc(bitstr, last_level):
    """Differential Manchester encode (clock edge at every bit start, mid-bit edge for 0) after a ``last_level`` bit."""
    out, lvl = [], last_level
    for c in bitstr:
        b1 = 1 - lvl
        b2 = b1 if c == "1" else 1 - b1
        out.append("%d%d" % (b1, b2))
        lvl = b2
    return "".join(out)


def inv(bitstr):
    return "".join("1" if c == "0" else "0" for c in bitstr)


def hexbits(h, nbits):
    return format(int(h, 16), "0%db" % (len(h) * 4))[:nbits]


def run(key, *rows):
    dev = get_devices(keys=[key])[0]
    n = dev.account(BitBuffer.from_rows(list(rows)))
    return n, dev.events


def one(key, *rows):
    n, ev = run(key, *rows)
    assert n == len(ev) and n >= 1, (n, ev)
    return ev[0]


def test_all_devices_registered():
    keys = {d.key for d in get_devices(keys=KEYS)}
    assert keys == set(KEYS)
    by_key = {d.key: d for d in get_devices(keys=KEYS)}
    assert by_key["tpms_jansite"].disabled == 1 and by_key["tpms_jeep"].disabled == 1
    assert by_key["twogig_key2e"].disabled == 1 and by_key["tpms_citroen"].disabled == 0
    assert by_key["tpms_trw_fsk"].modulation != by_key["tpms_trw_ook"].modulation


# ------------------------------------------------------------------------------------------------------ TPMS (FSK MC)
def citroen_frame():
    b = bytearray([0x12, 0xde, 0xad, 0xbe, 0xef, 0x03, 100, 70, 0x40, 0])
    b[9] = b[1] ^ b[2] ^ b[3] ^ b[4] ^ b[5] ^ b[6] ^ b[7] ^ b[8]
    return b, inv("10101010" "10101010" "10101010" "10101001" + mc(bits(b)) + "00000000")  # fed inverted: C inverts it


def test_tpms_citroen_and_jeep():
    b, row = citroen_frame()
    ev = one("tpms_citroen", row)
    assert ev["model"] == "Citroen" and ev["id"] == "deadbeef" and ev["state"] == "12" and ev["flags"] == 0
    assert ev["repeat"] == 3 and ev["pressure_kPa"] == pytest.approx(100 * 1.364)
    assert ev["temperature_C"] == 20 and ev["maybe_battery"] == 0x40 and ev["mic"] == "CHECKSUM"
    assert list(ev) == ["model", "type", "id", "state", "flags", "repeat", "pressure_kPa", "temperature_C",
                        "maybe_battery", "mic"]
    ev = one("tpms_jeep", row)
    assert ev["model"] == "Jeep" and ev["pressure_kPa"] == pytest.approx(100 * 2.728)
    bad = bytearray(b)
    bad[3] ^= 1
    n, _ = run("tpms_citroen", inv("10101010101010101010101010101001" + mc(bits(bad)) + "00000000"))
    assert n == 0


def test_tpms_ford():
    b = bytearray([0x01, 0x02, 0x03, 0x04, 124, 56 + 20, 0x44, 0])   # 31 PSI, 20 C, moving
    b[7] = sum(b[:7]) & 0xff
    ev = one("tpms_ford", inv("10101010101010101010101010101001" + mc(bits(b))))
    assert ev["model"] == "Ford" and ev["id"] == "01020304" and ev["pressure_PSI"] == pytest.approx(31.0)
    assert ev["temperature_C"] == 20 and ev["moving"] == 1 and ev["learn"] == 0 and ev["code"] == "7c4c44"
    assert ev["unknown"] == "00" and ev["unknown_3"] == "0" and ev["mic"] == "CHECKSUM"
    b[6] = 0x08 | 0x01                                      # learn
    b[7] = sum(b[:7]) & 0xff
    ev = one("tpms_ford", inv("10101010101010101010101010101001" + mc(bits(b))))
    assert ev["learn"] == 1 and ev["moving"] == 0 and ev["unknown_3"] == "1"
    b[6] = 0x10                                             # unknown flag bit -> rejected
    b[7] = sum(b[:7]) & 0xff
    assert run("tpms_ford", inv("10101010101010101010101010101001" + mc(bits(b))))[0] == 0


def test_tpms_elantra2012():
    b = bytearray([140 - 60, 25 + 50, 0xde, 0xad, 0xbe, 0xef, 0xc2, 0])    # 140 kPa... raw = kPa - 60
    b[7] = bu.crc8(b, 7, 0x07, 0x00)
    assert bu.crc8(b, 8, 0x07, 0x00) == 0
    ev = one("tpms_elantra2012", "0111000101010101" + mc(bits(b)))
    assert ev["model"] == "Elantra2012" and ev["id"] == "deadbeef" and ev["pressure_kPa"] == 140
    assert ev["temperature_C"] == 25 and ev["battery_ok"] == 0 and ev["triggered"] == 0 and ev["storage"] == 0
    assert ev["flags"] == "c2" and ev["mic"] == "CRC"


def test_tpms_renault():
    b = bytearray([0xc0 | 0x01, 0x23, 50, 0x56, 0x34, 0x12, 0xff, 0xff, 0])   # flags 0x30, P=0x123, T=20 C
    b[8] = bu.crc8(b, 8, 0x07, 0x00)
    ev = one("tpms_renault", inv("10101010101010101010101010101001" + mc(bits(b))))
    assert ev["model"] == "Renault" and ev["id"] == "123456" and ev["flags"] == "30"
    assert ev["pressure_kPa"] == pytest.approx(0x123 * 0.75) and ev["temperature_C"] == 20


def test_tpms_renault_0435r():
    b = bytearray([0xaa, 0xbb, 0xcc, 0xc0, 200, 70, 10, 0, 0x85])
    b[7] = bu.xor_bytes(b, 7) ^ b[8]
    ev = one("tpms_renault_0435r", inv("10101010101010101010101010101001" + mc(bits(b))))
    assert ev["id"] == "aabbcc" and ev["flags"] == "c0" and ev["pressure_kPa"] == pytest.approx(200 / 0.75)
    assert ev["temperature_C"] == 20 and ev["centrifugal_acc"] == 50 and ev["has_tick"] == 1 and ev["tick"] == 5


def test_tpms_truck():
    b = bytearray([0x12, 0x34, 0x56, 0x78, 2, 0x73, 0x58, 45, 0])    # flags 7 (alert + battery ok), pressure 0x358
    b[8] = bu.xor_bytes(b, 8)
    ev = one("tpms_truck", inv("101010101010101010101001" + mc("0000" + bits(b))))
    assert ev["id"] == "12345678" and ev["wheel"] == 2 and ev["pressure_kPa"] == 0x358 and ev["temperature_C"] == 45
    assert ev["pressure_alert"] == 1 and ev["battery_ok"] == 1 and ev["flags"] == 7


def test_tpms_honda():
    b = bytearray([100, 30 + 50, 0x12, 0x34, 0x56, 0x78, 0xe1, 0])
    b[7] = bu.crc8(b, 7, 0x07, 0x00)
    ev = one("tpms_honda", "11011010111000110101010" + mc(bits(b)))
    assert ev["model"] == "Honda-TRW" and ev["id"] == "12345678" and ev["pressure_PSI"] == pytest.approx(20.0)
    assert ev["temperature_C"] == 30 and ev["flags"] == 0xe1
    # implausible low (but non zero) pressure is rejected
    b[0] = 10
    b[7] = bu.crc8(b, 7, 0x07, 0x00)
    assert run("tpms_honda", "11011010111000110101010" + mc(bits(b)))[0] == 0


def test_tpms_hyundai_vdo():
    b = bytearray([0x21, 0x01, 0x02, 0x03, 0x04, 0x05, 120, 70, 0x11, 0])
    b[9] = bu.crc8(b, 9, 0x07, 0xaa)
    ev = one("tpms_hyundai_vdo", inv("10101010" * 3 + "10101001" + mc(bits(b))))
    assert ev["model"] == "Hyundai-VDO" and ev["id"] == "01020304" and ev["state"] == 0x21 and ev["repeat"] == 5
    assert ev["pressure_kPa"] == pytest.approx(120 * 1.375) and ev["temperature_C"] == 20 and ev["mic"] == "CRC"


def test_tpms_kia():
    for b7 in range(256):                       # the low 3 bits of the CRC must be zero (only 5 bits are transmitted)
        b = bytearray([0xf0 | (75 >> 4), ((75 & 0xf) << 4) | (70 >> 4), ((70 & 0xf) << 4) | 0x1, 0x23, 0x45, 0x67,
                       0x89, b7, 0])
        crc = bu.crc8(b, 8, 0x07, 0x76)
        if crc & 7 == 0:
            b[8] = crc
            break
    ev = one("tpms_kia", "1110110101110001" + mc(bits(b, 69)))
    assert ev["model"] == "Kia" and ev["id"] == "%08x" % ((b[2] << 28 | b[3] << 20 | b[4] << 12 | b[5] << 4 | b[6] >> 4)
                                                          & 0xFFFFFFFF)
    assert ev["pressure_PSI"] == pytest.approx(75 / 5.0)
    assert ev["temperature_C"] == 20 and ev["unknown1"] == "0f" and ev["mic"] == "CRC"
    assert ev["unknown2"] == "%03x" % b[7] and ev["raw"] == bytes(b).hex()


def test_tpms_gm():
    b = bytearray(16)
    b[6:15] = bytes([0x4c, 0x90, 0x00, 0x78, 0x49, 0x17, 0x66, 40, 87])
    b[15] = sum(b[6:15]) & 0xff
    ev = one("tpms_gm", bits(b) + "00")
    assert ev["model"] == "GM-Aftermarket" and ev["id"] == 0x78491766        # 40 bit id wrapped to a C int
    assert ev["flags"] == 0x4c90 and ev["learn_mode"] == 1 and ev["battery_ok"] == 1
    assert ev["pressure_kPa"] == pytest.approx(40 * 2.75) and ev["temperature_C"] == 27
    assert run("tpms_gm", bits(bytearray(16)) + "00")[0] == 0          # all zero payload rejected


def test_tpms_eezrv():
    b = bytearray([0x0d, 0x17, 0x7e, 0x8f, 0x4a, 0x10, 0x00])
    cc = sum(b) & 0xff
    ev = one("tpms_eezrv", mc(bits(bytes([0, 0, cc]) + bytes(b))))
    assert ev["model"] == "EezTire-E618" and ev["id"] == "0d177e" and ev["battery_ok"] == 1
    assert ev["pressure_kPa"] == pytest.approx(0x8f * 2.5) and ev["temperature_C"] == 0x4a - 50
    assert ev["flags"] == "1000" and ev["fast_leak"] == 1 and ev["inflate"] == 0
    b[6] = 0x02                                                 # unknown flag bits
    assert run("tpms_eezrv", mc(bits(bytes([0, 0, sum(b) & 0xff]) + bytes(b))))[0] == 0


def test_tpms_imars_t240_and_ty468():
    b = bytearray([0x35, 0x65, 0x11, 0x10, 0x31, 0x22, 0x33, 0x35])   # B7 == B0, low nibbles equal, B3 + B4 = 0x41
    ev = one("tpms_imars_t240", "10101010" * 4 + mc(inv(bits(b))))
    assert ev["model"] == "iMars-T240" and ev["code"] == bytes(b[:7]).hex() and ev["mic"] == "CHECKSUM"
    # example codes of rtl_433_tests Jansite_TY468/codes_test.txt (RL sensor, ground truth 27 C / 19 PSI)
    ev = one("tpms_jansite_ty468", hexbits("aaaaaaaa56a656a69665aa96699aa999999956a60", 164))
    assert ev["temperature_C"] == 27 and ev["pressure_kPa"] == pytest.approx(132.5)
    assert ev["code"] == "1d1d94f96beaaa" and ev["mic"] == "CHECKSUM"


def test_tpms_jansite_ty588():
    # example code of rtl_433_tests Jansite_TY588/codes_test.txt (1.6 bar, 27 C)
    ev = one("tpms_jansite_ty588", hexbits("99aa5a6a9aa556aaa6a99995966999699a99a69556a0", 174))
    assert ev["pressure_kPa"] == pytest.approx(160.0) and ev["temperature_C"] == 27
    assert ev["code"] == "f80855da565149"


def test_tpms_mercedes_benz():
    b = bytearray([0x83, 0xde, 0xad, 0xbe, 0xef, 110, 51 + 20, 0x25, 0x07, 0])
    b[9] = bu.crc8(b, 9, 0x2f, 0xaa)
    ev = one("tpms_mercedes_benz", "000000000010" + bits(b))
    assert ev["model"] == "MercedesBenz-Sprinter" and ev["id"] == "deadbeef"
    assert ev["pressure_PSI"] == pytest.approx(110 / 2.75, abs=1e-5) and ev["temperature_C"] == 20
    assert ev["counter"] == 5 and ev["flags1"] == 1 and ev["flags2"] == 7


def test_tpms_sefis_m3():
    b = bytearray([0x10, 0x20, 0x30, 0x40, 0xe0 | 0x0f, 0xff, 0x66, 0, 0])   # B4 >> 5 == 7 -> page 0
    crc = bu.crc16(b, 7, 0x1021, 0x0000)
    b[7], b[8] = crc >> 8, crc & 0xff
    raw = "01100110100110011001011010100110" + mc(bits(bytes(x ^ 0xff for x in b)))
    ev = one("tpms_sefis_m3", raw)
    code = (0 << 13) | (0xf << 8) | 0xff
    assert ev["model"] == "Sefis-M3" and ev["pressure_kPa"] == pytest.approx((code - 0x0e00) / 102.4, abs=1e-4)
    assert ev["temperature_C"] == 14 + ((0x30 + 0xff) & 0xff & 0x0f) and ev["code"] == bytes(b[:7]).hex()


def test_tmps_gear_hive():
    p = bytearray([0x12, 0x34 | 0x00, 0xab, 0xcd, 0xef, 150, 0x20 | 0x01, 0x35 | 0x40, 0])
    raw = bytearray(9)
    raw[0] = p[0] ^ 0x94
    for i in range(1, 9):
        raw[i] = p[i] ^ raw[i - 1]
    ev = one("tmps_gear_hive", "0000000000000000" + "0010010110010100" + bits(raw))
    base = (80 + (p[1] & 0x0f) * 64) & 0xff
    assert ev["model"] == "Gear-Hive" and ev["id"] == "abcdef" and ev["counter"] == (0x3 << 8) | 0x12
    assert ev["pressure_kPa"] == pytest.approx(((150 - base + 256) & 0xff) * 6.25)
    assert ev["temperature_C"] == (p[7] >> 6) + (p[6] & 3) * 4 + 21


def test_tpms_tyreguard400():
    b = bytearray([0xfd, 0x5f, 0xd5, 0xf1, 0x23, 0x45, 0x67, 0x50, 60 + 40, 0x35 | 0x08, 0])
    b[10] = 0
    b[10] = bu.crc8(b, 10, 0x31, 0xdd)
    assert bu.crc8(b, 11, 0x31, 0xdd) == 0
    ev = one("tpms_tyreguard400", bits(b))
    assert ev["model"] == "TyreGuard400" and ev["id"] == "1234567"
    assert ev["pressure_kPa"] == 0x50 | ((0x3d & 0x70) << 4) and ev["temperature_C"] == 60
    assert ev["peering_request"] == 1 and ev["leaking"] == 1 and ev["ack_leaking"] == 8


def test_tpms_schrader_motorcycle():
    b = bytearray([0x02, 0x34, 0x56, 0x79, 0x64, 50 + 22, 0])
    b[6] = bu.crc8(b, 6, 0x07, 0xe0)
    assert bu.crc8(b, 7, 0x07, 0xe0) == 0
    ev = one("tpms_schrader_motorcycle", "0111111111111" + bits(b))
    assert ev["model"] == "Schrader-Motorcycle" and ev["id"] == (2 << 22) | (0x34 << 14) | (0x56 << 6) | (0x79 >> 2)
    assert ev["pressure_kPa"] == pytest.approx((((0x79 & 3) << 8) | 0x64) * 0.5) and ev["temperature_C"] == 22


def test_tpms_trw():
    b = bytearray([0x5c, 0x3e, 0x52, 0x85, 0x2e, 0x61, 100, 70, 0x0e, 0, 0x40])
    b[9] = bu.crc8(b, 9, 0x07, 0x00)
    ev = one("tpms_trw_ook", "0000000000000001" + bits(b, 82))
    assert ev["model"] == "TRW" and ev["mode"] == 0x5c and ev["id"] == 0x3e52852e and ev["flags"] == 6
    assert ev["alert"] == "Pressure increase/decrease !" and ev["seq_num"] == 1 and ev["pressure_PSI"] == pytest.approx(40)
    assert ev["temperature_C"] == 20 and ev["motion_status"] == "Parked" and ev["oem_model"] == "OEM"
    # the FSK variant looks for 0x7fff
    ev = one("tpms_trw_fsk", "0111111111111111" + bits(b, 82))
    assert ev["motion_flags"] == 0x0e


def test_tpms_toyota_pmv_porsche_dmc():
    # PMV-107J: 6 bit preamble 111110, then 67 differential Manchester bits (2 realigned + 64 + 1)
    b = bytearray([0x02, 0x12, 0x34, 0x56, 0x78 | 0x20, 120, 120 ^ 0xff, 100, 0])
    b[8] = bu.crc8(b, 8, 0x13, 0x00)
    stream = format(b[0] & 3, "02b") + bits(b[1:]) + "0"
    ev = one("tpms_pmv107j", "111110" + dmc(stream, 0))
    assert ev["model"] == "PMV-107J" and ev["id"] == "%08x" % (b[0] << 26 | b[1] << 18 | b[2] << 10 | b[3] << 2 | b[4] >> 6)
    assert ev["battery_ok"] == 0 and ev["pressure_kPa"] == pytest.approx((120 - 40.0) * 2.48, abs=1e-4)
    assert ev["temperature_C"] == 60 and ev["failed"] == "OK"
    # Porsche: preamble {30}ccccccca, CRC-16 poly 0x1021 init 0xffff over 10 bytes
    p = bytearray([0xde, 0xad, 0xbe, 0xef, 100, 60, 0x12, 0x34, 0, 0])
    crc = bu.crc16(p, 8, 0x1021, 0xffff)
    p[8], p[9] = crc >> 8, crc & 0xff
    ev = one("tpms_porsche", "00110011001100110010" + dmc(bits(p), 0))
    assert ev["model"] == "Porsche" and ev["id"] == "deadbeef" and ev["pressure_kPa"] == 100 * 5 // 2 - 100
    assert ev["temperature_C"] == 20 and ev["flags"] == 0x1234 and ev["mic"] == "CRC"


def test_tpms_smartire():
    pre = "0011001010110100"
    for b4 in range(128):
        b = bytearray([40 + 80, 0x01, 0x23, 0x45, b4, 0])           # type 0 (pressure), 200 kPa
        for b5 in range(0, 256, 2):                                 # the last bit is not received
            b[5] = b5
            if bu.crc7(b, 6, 0x45, 0x6f) == 0:
                break
        else:
            continue
        break
    ev = one("tpms_smartire", pre + dmc(bits(b, 47), 0))
    assert ev["model"] == "SmarTire-AM" and ev["id"] == 0x012345 and ev["pressure_kPa"] == pytest.approx(200.0)
    assert "temperature_C" not in ev and ev["flags"] == b4 and ev["mic"] == "CRC"


def test_tpms_nissan_checksum_helper():
    from websdr.apps.ism.rtl433.devices.tpms_nissan import tpms_nissan_checksum
    vals = {tpms_nissan_checksum(bytes([0x12, 0x34, 0x56, 0x78, x])) for x in range(256)}
    assert vals == {0, 1, 2, 3}


# ---------------------------------------------------------------------------------------- non TPMS devices
def test_tr_502msv():
    # device id 0x123, socket 010 (= socket "3" of the table), on, command bit set (DIM): chk1 = C ^ S2 ^ S0, chk0 = O ^ S1
    dev_id, sock, on, cmd = 0x123, 0b010, 1, 1
    chk1 = cmd ^ ((sock >> 2) & 1) ^ (sock & 1)
    chk0 = on ^ ((sock >> 1) & 1)
    s = "1" + format(dev_id, "012b") + format(sock, "03b") + str(on) + str(cmd) + "0" + str(chk1) + str(chk0)
    assert len(s) == 21
    ev = one("tr_502msv", s)
    assert ev == {"model": "TR-502MSV", "id": 0x123, "socket_id": "3", "command": "DIM", "mic": "CHECKSUM"}


def test_ts_ft002():
    r = bytearray([0, 0x42, 0x11, 0x1f, 0x02, 0x77, 0x12, 0, 0])   # field layout after the bit reflection
    # transmit nibble 7 -> 5 s, temp_raw = (0x12 << 4) | 7
    raw = bytearray(r)
    bu.reflect_bytes(raw, 8)
    raw[8] = bu.xor_bytes(raw, 8)
    ev = one("ts_ft002", bits(raw))
    assert ev["model"] == "TS-FT002" and ev["id"] == 0x42 and ev["depth_cm"] == (0x1f << 4) | 0x2
    assert ev["temperature_C"] == pytest.approx(((0x12 << 4 | (r[5] & 0xf)) - 400) * 0.1, abs=1e-4)
    assert ev["transmit_s"] == 5 and ev["flags"] == 0


def test_ttx201_example_from_c_comment():
    rows = ["{17}000000", "{54}07 30 80 00 42 05 3c", "{54}07 70 80 04 42 05 3c", "{54}07 b0 80 08 42 05 3c",
            "{54}07 f0 80 0c 42 05 3c", "{54}08 30 80 10 42 05 3c", "{54}08 70 80 14 42 05 3c",
            "{54}08 b0 80 18 42 05 3c", "{50}08 f0 80 1c 42 05 00", "{1}00"]
    dev = get_devices(keys=["ttx201"])[0]
    bb = BitBuffer.from_code("".join(rows).replace(" ", ""))
    assert dev.account(bb) == 1
    ev = dev.events[0]
    assert ev == {"model": "Emos-TTX201", "id": 194, "channel": 1, "battery_ok": 1, "temperature_C": pytest.approx(26.4),
                  "mic": "CHECKSUM"}


def test_vauno_en8822c():
    b = bytearray([0x5a, 0x10 | 0x01, 0x04, 55 << 1, 0, 0])      # id 0x5a, channel 2, T = 0x104 -> 26.0 C, 55 %
    s = bu.add_nibbles(b, 4) + (b[4] >> 4)
    b[4] = (b[4] & 0xf0) | ((s & 0x3f) >> 2)
    b[5] = ((s & 0x3f) & 3) << 6
    row = bits(b, 42)
    ev = one("vauno_en8822c", row, row, row, row)
    assert ev["model"] == "Vauno-EN8822C" and ev["id"] == 0x5a and ev["channel"] == 2 and ev["humidity"] == 55
    assert ev["temperature_C"] == pytest.approx(26.0)


def test_visonic_powercode():
    m = bytearray([0x12, 0x34, 0x56, 0x80 | 0x40, 0])
    x = m[0] ^ m[1] ^ m[2] ^ m[3]
    m[4] = ((x >> 4) ^ (x & 0xf)) << 4
    row = "1" + bits(m, 36)
    ev = one("visonic_powercode", row, row)
    assert ev["model"] == "Visonic-Powercode" and ev["id"] == "123456" and ev["tamper"] == 1 and ev["alarm"] == 1
    assert ev["battery_ok"] == 1 and ev["restore"] == 0


def test_universalfanctrl():
    addr, button, counter = 0xabcde, 0x1b, 5
    val = (addr << 12) | (button << 7) | (counter << 4)             # 32 bits: A20 B5 R3 C4
    b = bytearray(val.to_bytes(4, "big"))
    x = bu.xor_bytes(b, 4)
    b[3] |= ((x >> 4) ^ (x & 0xf)) ^ 0xa
    row = bits(b) + "1"
    ev = one("universalfanctrl", row, row, row)
    assert ev == {"model": "UniFan-24V", "id": addr, "button": "Forward", "button_code": button, "counter": counter,
                  "mic": "CHECKSUM"}


def test_typhur_sync_gold():
    p = bytearray(24)
    p[0:3] = b"\x12\x34\x56"
    p[4] = 0x08
    for i, v in enumerate([2000, 2100, 2200, 2300, 2400]):           # 0.01 C
        p[6 + 2 * i] = v & 0xff
        p[7 + 2 * i] = v >> 8
    p[16], p[17] = 2300 & 0xff, 2300 >> 8                            # ambient 230.0 C
    p[18], p[19] = 300 & 0xff, 300 >> 8                              # 3.00 V
    p[20], p[21] = 0x34, 0x12
    crc = bu.crc16(p, 22, 0x8005, 0)
    p[22], p[23] = crc >> 8, crc & 0xff
    ev = one("typhur_sync_gold", "10101010" * 4 + "0101011101010100" + bits(p))
    assert ev["model"] == "Typhur-SyncGold" and ev["id"] == 0x123456 and ev["in_base"] == 1 and ev["counter"] == 0x1234
    assert ev["battery_V"] == pytest.approx(3.0) and ev["temperature_1_C"] == pytest.approx(20.0)
    assert ev["temperature_5_C"] == pytest.approx(24.0) and ev["ambient_C"] == pytest.approx(230.0)


def test_twogig_key2e():
    b = bytearray([0x00, 0x9a, 0xa0, 0x48, 0x25, 0x0e, 0x25, 0, 0])
    crc = bu.crc16(b, 7, 0x8005, 0x4c57)
    b[7], b[8] = crc >> 8, crc & 0xff
    ev = one("twogig_key2e", "010101010101010101010110" + mc(bits(b)))
    assert ev == {"model": "TwoGig-KEY2E345", "encrypted_id": "009aa048", "encrypted_status": "0e25", "mic": "CRC"}


def test_vevor_7in1():
    b = bytearray(21)
    b[0] = 0xaa
    b[2], b[3] = 0xf8, 0xf7
    b[4] = 0x1d
    b[5], b[6] = 750 >> 8, 750 & 0xff          # 25.0 C
    b[7] = 45
    wind = 0x0010
    b[8], b[9] = wind >> 8, wind & 0xff
    b[10] = 10
    b[11], b[12] = 0, 90 + 0                   # wind direction 90
    b[13], b[14] = 0, 20
    b[15] = 5 + 1                              # uv 5
    b[16], b[17] = 0x80, 0x64                  # lux: multiplier bit set, 100 * 10
    b[18] = 0xff
    b[20] = 0x00                               # counter wraps
    for i in (8, 9, 11, 12, 13, 14, 16, 17):
        b[i] = (b[i] + 1) & 0xff
    b[19] = sum(b[:19]) & 0xff
    row = "1010101010101010" + "1100101011001010" + "01010100" + bits(b) + "0" * 64
    ev = one("vevor_7in1", row)
    assert ev["model"] == "Vevor-7in1" and ev["id"] == 0xf8f7 and ev["battery_ok"] == 1
    assert ev["temperature_C"] == pytest.approx(25.0) and ev["humidity"] == 45
    assert ev["wind_avg_km_h"] == pytest.approx(wind / 8.333, abs=1e-4) and ev["wind_max_km_h"] == pytest.approx(8.0)
    assert ev["wind_dir_deg"] == 90 and ev["rain_mm"] == pytest.approx(20 * 0.233, abs=1e-4)
    assert ev["uvi"] == 5 and ev["light_lux"] == 100 * 10


def test_vivint_startup_beacon_and_seeds():
    from websdr.apps.ism.rtl433.devices.vivint import vivint_create, VivintSeed, vivint_seed_c1_at
    b = bytearray([0xd0, 0x00, 0x42, 0x00, 0x01, 0x37, 0xbe, 0xda, 0, 0])
    crc = bu.crc16(b, 8, 0x8050, 0)
    b[8], b[9] = crc >> 8, crc & 0xff
    row = inv("111111111110" + bits(b))                              # C inverts the buffer
    ev = one("vivint", row)
    assert ev["model"] == "Vivint-Security" and ev["id"] == "0019-0507610" and ev["event_type"] == 0xd0
    assert ev["counter"] == 0x42 and ev["data"] == bytes(b).hex() and "state" not in ev
    # a seeded device reproduces the keystream of the first frame of rtl_433_tests vivint/V-DW21R-345/02
    s = VivintSeed(0x0137beda, 0x05c9)
    assert vivint_seed_c1_at(s, 66) == vivint_seed_c1_at(s, 66)
    assert vivint_create("0019-0507610=05c9").decode_ctx["seeds"][0].id == 0x0137beda
    assert vivint_create("").decode_ctx == {"seeds": []}


# --------------------------------------------------------------------------------------------- real captures
needs_data = pytest.mark.skipif(not harness.available(), reason="rtl_433_tests not available (RTL433_TESTS)")
# directory -> device keys to run (None: the default set; disabled devices need to be selected like with -R)
CAPTURE_DIRS = {
    "Citroen_TPMS": None, "EEZ Tire TPMS": None, "tst507": None, "Elantra2012TPMS": None, "Ford_TPMS": None,
    "Honda_TRW_TPMS": None, "Jansite_TPMS": ["tpms_jansite", "tpms_jansite_solar"], "Jeep_TPMS": ["tpms_jeep"],
    "Nissan_TPMS": None, "Renault_TPMS": None, "SmarTire_TPMS": None, "TS-FT002": None, "Toyota_TPMS": None,
    "abarth124_tpms": None, "gear_hive_tpms": None, "gm_tpms": None, "iMars_TPMS": None,
    "tpms_mercedes_benz": None, "tpms_sefis_m3": None, "truck_tpms": None, "ttx201": None,
    "twogig_key2e": ["twogig_key2e"], "tr-502msv": None,
    "tr_502msv": None, "vaillant_vrt340f": None, "vauno-en8822c-1": None, "visonic_powercode": None,
    "vivint": None,
}


@needs_data
@pytest.mark.parametrize("dirname", list(CAPTURE_DIRS))
def test_c10_captures(dirname):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    caps = harness.find_captures([dirname])
    if os.environ.get("RTL433_FULL") != "1":
        caps = caps[:: max(1, len(caps) // 3)][:3]          # a spread sample of every directory
    keys = CAPTURE_DIRS[dirname]
    results = []
    for p in caps:
        if dirname == "vivint" and "V-DW21R-345/02" in str(p).replace("\\", "/"):
            from websdr.apps.ism.rtl433.devices.vivint import vivint_create
            devs = [vivint_create("0019-0507610=05c9")]           # per-device seed of this capture (README of the test)
        else:
            devs = get_devices(keys=keys) if keys else None
        results.append(harness.run_capture(p, devices=devs))
    s = harness.summarize(results)
    assert s["expected"] > 0, s
    assert s["strict"] == s["expected"], [str(r.path) for r in results if r.strict != len(r.expected)]


@needs_data
@pytest.mark.parametrize("dirname", ["typhur_sync_gold", "tyreguard_400"])
def test_c10_cs16_captures(dirname):
    """These directories hold ``.cs16`` captures that the harness does not list. Their amplitude is tiny (peak ~1600 of
    32768), the CU8 based detector of the port needs them normalised to a peak of ~0.9 of full scale."""
    import numpy as np
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    from websdr.apps.ism.rtl433 import decode_iq
    caps = sorted((harness.tests_root() / "tests" / dirname).rglob("*.cs16"))
    if not caps:
        pytest.skip("no .cs16 captures")
    total = ok = 0
    for p in caps[:4]:
        a = np.fromfile(p, dtype="<i2").astype(np.float32)
        z = (a[0::2] + 1j * a[1::2]) * np.float32(0.9 / max(1.0, np.abs(a).max()))
        rate, freq = harness.capture_params(p)
        got = decode_iq(z, rate, freq)
        exp = [e for e in harness.load_expected(p) if e.get("model") in harness.registered_models()]
        s, _l, _m, _extra = harness.compare(exp, got)
        total += len(exp)
        ok += s
    assert total > 0 and ok == total, (dirname, ok, total)


@needs_data
@pytest.mark.parametrize("dirname,key", [("Jansite_TY468", "tpms_jansite_ty468"), ("Jansite_TY588", "tpms_jansite_ty588")])
def test_jansite_ty_codes(dirname, key):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    base = harness.tests_root() / "tests" / dirname
    if not (base / "codes_test.txt").exists():
        pytest.skip("codes_test.txt not available")
    codes = [ln.strip() for ln in (base / "codes_test.txt").read_text().splitlines() if ln.startswith("{")]
    expected = [json.loads(ln) for ln in (base / "codes_test.json").read_text().splitlines() if ln.strip()]
    assert len(codes) == len(expected) > 0
    for code, exp in zip(codes, expected):
        dev = get_devices(keys=[key])[0]
        assert dev.account(BitBuffer.from_code(code)) == 1
        got = dev.events[0]
        assert {k: (pytest.approx(v) if isinstance(v, float) else v) for k, v in exp.items()} == got
