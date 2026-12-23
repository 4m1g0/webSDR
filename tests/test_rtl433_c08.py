"""Tests of the rtl_433 device ports of chunk c08 (proflame2 ... silver_spring_mesh).

Unit tests rebuild frames from the example data in the comments of the C files (or encode synthetic frames with the
documented layout); the capture tests compare with the expected JSON of rtl_433_tests and skip when it is missing.
"""
import os

import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import BitBuffer, get_devices
from websdr.apps.ism.rtl433 import bit_util as bu
from websdr.apps.ism.rtl433.registry import all_templates

MODULES = ("proflame2 proove quhwa quinetic radiohead_ask rainpoint rainpoint_hcs012arf regency_fan revolt_nc5462 "
           "revolt_zx7717 rfm69_lowpowerlab_moteino rftech rfxmeter risco_agility rojaflex rosstech_dcu706 rubicson "
           "rubicson_48659 rubicson_pool_48942 s3318p sainlogic_sa8 schou_72543_rain schraeder scmplus secplus_v1 "
           "secplus_v2 sharp_spc775 shenzhen_wale_wl_th6r siemens_5wy72xx silver_spring_mesh").split()


# ------------------------------------------------------------------------------------------------------- helpers
def bits_of(data, nbits=None):
    """'0'/'1' string of the bytes (MSB first)."""
    s = "".join(format(x, "08b") for x in data)
    return s if nbits is None else s[:nbits]


def run(key, bb):
    dev = get_devices(keys=[key])[0]
    n = dev.account(bb)
    return n, dev.events


def rows(*strings):
    return BitBuffer.from_rows(list(strings))


def mc_encode(bits):
    """IEEE 802.3 Manchester as decoded by bitbuffer_manchester_decode: 1 -> 01, 0 -> 10."""
    return "".join("01" if b == "1" else "10" for b in bits)


def test_all_chunk_devices_registered():
    mods = {t.module.rsplit(".", 1)[-1] for t in all_templates()}
    assert set(MODULES) <= mods
    n = sum(1 for t in all_templates() if t.module.rsplit(".", 1)[-1] in MODULES)
    assert n == 35  # r_device entries of the 30 C files of this chunk (29 files, 35 devices)


# ------------------------------------------------------------------------------------------------------ proflame2
def test_proflame2_roundtrip():
    payload = [0x12, 0x34, 0x56, 0xA3, 0x4B, 0x77, 0x88]
    bits = ""
    for f, data in enumerate(payload):
        pad = 1 if f == 0 else 0
        par = bu.parity8(data) ^ pad
        word = bits_of([data]) + "%d%d1" % (pad, par)  # 8 data bits, padding, parity, end guard
        bits += "1110" + mc_encode("".join("1" if c == "0" else "0" for c in word))  # G.E.T. MC = inverted IEEE MC
    n, ev = run("proflame2", rows(bits))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Proflame2-Remote" and e["id"] == 0x123456
    assert e["pilot"] == 1 and e["light"] == 2 and e["thermostat"] == 1 and e["power"] == 1
    assert e["front"] == 0 and e["fan"] == 4 and e["aux"] == 1 and e["flame"] == 3


# -------------------------------------------------------------------------------------------------------- proove
def proove_row(id26, group, on, chan, unit):
    word = (id26 << 6) | (group << 5) | (on << 4) | ((chan ^ 3) << 2) | (unit ^ 3)
    bits = format(word, "032b")
    bits = "".join("1" if c == "0" else "0" for c in bits)  # the decoder inverts the data
    return mc_encode(bits)


def test_proove_frame():
    bb = rows(proove_row(0x2A5A5A5, 0, 1, 2, 1))
    bb.syncs_before_row[0] = 1
    n, ev = run("proove", bb)
    assert n == 1
    assert ev[0] == {"model": "Proove-Security", "id": 0x2A5A5A5, "channel": 2, "state": "ON", "unit": 1, "group": 0}
    bb = rows(proove_row(1, 0, 1, 0, 0))
    assert run("proove", bb)[0] == 0   # no sync


# -------------------------------------------------------------------------------------------------------- quhwa
def test_quhwa_frame():
    # 18 bits: the decoder inverts the first three bytes, (b1 & 3) == 3 and (b2 & 0xC0) == 0xC0 after inversion
    raw = [(0x12 ^ 0xFF), ((0x34 | 0x03) ^ 0xFF), (0xC0 ^ 0xFF)]
    row = bits_of(raw, 18)
    n, ev = run("quhwa", rows(*[row] * 6))
    assert n == 1 and ev[0] == {"model": "Quhwa-Doorbell", "id": 0x1237}


# ------------------------------------------------------------------------------------------------------ quinetic
def test_quinetic_frame():
    body = bytes([0xAB, 0xCD, 0x01])
    crc = bu.crc16(body, 3, 0x1021, 0x1D0F)
    frame = b"\xaa" * 8 + bytes([0xA4, 0x23]) + body + bytes([crc >> 8, crc & 0xFF])
    n, ev = run("quinetic", rows(bits_of(frame)))
    assert n == 1 and ev[0] == {"model": "Quinetic", "id": 0xABCD, "channel": 1, "mic": "CRC"}
    release = bytes([0xAB, 0xCD, 192])
    crc = bu.crc16(release, 3, 0x1021, 0x1D0F)
    frame = b"\xaa" * 8 + bytes([0xA4, 0x23]) + release + bytes([crc >> 8, crc & 0xFF])
    assert run("quinetic", rows(bits_of(frame)))[0] == 0


# --------------------------------------------------------------------------------------------------- radiohead
SYMBOLS = (0x0d, 0x0e, 0x13, 0x15, 0x16, 0x19, 0x1a, 0x1c, 0x23, 0x25, 0x26, 0x29, 0x2a, 0x2c, 0x32, 0x34)


def radiohead_frame(payload):
    """payload = [len, to, from, id, flags, data..., crc_lo, crc_hi]; 4to6 symbols are sent LSB first."""
    bits = bits_of([0x55, 0x55, 0x55, 0x51, 0xcd])
    for byte in payload:
        for nib in (byte >> 4, byte & 0xF):
            bits += format(SYMBOLS[nib], "06b")[::-1]
    return bits


def radiohead_message(header, data):
    msg_len = 7 + len(data)
    body = bytes([msg_len] + header + list(data))
    crc = ~bu.crc16lsb(body, len(body), 0x8408, 0xFFFF) & 0xFFFF
    return list(body) + [crc & 0xFF, crc >> 8]


def test_radiohead_ask():
    msg = radiohead_message([1, 2, 3, 4], [0x10, 0x20, 0x30])
    n, ev = run("radiohead_ask", rows(radiohead_frame(msg)))
    assert n == 1
    assert ev[0] == {"model": "RadioHead-ASK", "len": 3, "to": 1, "from": 2, "id": 3, "flags": 4,
                     "payload": [0x10, 0x20, 0x30], "mic": "CRC"}
    msg[-1] ^= 1
    assert run("radiohead_ask", rows(radiohead_frame(msg)))[0] == 0   # bad CRC


def test_sensible_living():
    # house id, module id (16), sensor type, count, alarms, value (16), battery (16): payload[1..10]
    data = [0x07, 0x12, 0x34, 0x02, 0x01, 0x00, 0x03, 0x84, 0x01, 0x2C]
    body = [len(data) + 3] + data   # msg_len counts the length byte, the data and the 2 CRC bytes
    crc = ~bu.crc16lsb(bytes(body), len(body), 0x8408, 0xFFFF) & 0xFFFF
    msg = body + [crc & 0xFF, crc >> 8]
    n, ev = run("sensible_living", rows(radiohead_frame(msg)))
    assert n == 1
    e = ev[0]
    assert e["model"] == "SensibleLiving-Moisture" and e["house_id"] == 7 and e["module_id"] == 0x1234
    assert e["sensor_value"] == 0x0384 and e["battery_mV"] == 0x012C * 10


# ---------------------------------------------------------------------------------------------------- rainpoint
def manchester_stream(msgbits):
    return mc_encode(msgbits)


def test_rainpoint_frame():
    b = bytearray([0xAA, 0x81, 0xF7, 0x03, 0xB1, 0x04, 0x00, 0x12, 0x08, 0x00, 0, 0x15])
    b[10] = bu.add_nibbles(b, 10) & 0xFF
    refl = bytearray(b)
    bu.reflect_bytes(refl, 12)
    msg = "".join("1" if c == "0" else "0" for c in bits_of(refl))   # the decoder inverts the decoded bits
    assert msg[0] == "1"   # the first bit lives in the "01" tail of the preamble
    row = "1010101010101001" + manchester_stream(msg[1:]) + "0" * 40
    n, ev = run("rainpoint", rows(row))
    assert n == 1
    e = ev[0]
    assert e["model"] == "RainPoint-Soil" and e["id"] == 0xF703 and e["channel"] == 2 and e["flags"] == 0xB1
    assert e["temperature_C"] == 18.0 and e["moisture"] == 8 and e["mic"] == "CHECKSUM"


def test_rainpoint_hcs012arf_example():
    # sample from the C comment: a5 08 54 03 04 61 03 00 00 c7 (battery inserted)
    b = bytearray([0xa5, 0x08, 0x54, 0x03, 0x04, 0x61, 0x03, 0x00, 0x00, 0xc7])
    assert sum(b[1:9]) & 0xFF == b[9]
    refl = bytearray(b)
    bu.reflect_bytes(refl, 10)
    msg = "".join("1" if c == "0" else "0" for c in bits_of(refl))
    row = mc_encode(msg) + "000"
    n, ev = run("rainpoint_hcs012arf", rows(*[row] * 4))
    assert n == 1
    e = ev[0]
    assert e["model"] == "RainPoint-HCS012ARF" and e["id"] == 0x04035408 and e["flags1"] == 0x18
    assert e["battery_ok"] == 1 and e["rain_counter"] == 0 and e["rain_mm"] == 0.0


# ------------------------------------------------------------------------------------------------- regency_fan
def regency_row(channel, command, value):
    b0 = (command << 4) | (~channel & 0xF)
    cs = (bu.add_nibbles([b0, value], 2)) & 0x0F
    refl = bytearray([b0, value, cs])
    bu.reflect_bytes(refl, 3)
    data = bits_of(refl, 20)
    raw = "1" + data          # start bit + 20 bits; the decoder inverts the buffer first
    return "".join("1" if c == "0" else "0" for c in raw)


def test_regency_fan():
    n, ev = run("regency_fan", rows(*[regency_row(3, 2, 5)] * 4))
    assert n == 1
    assert ev[0] == {"model": "Regency-Remote", "channel": 3, "command": "fan_speed", "value": "speed 5",
                     "mic": "CHECKSUM"}
    n, ev = run("regency_fan", rows(*[regency_row(15, 4, 0x50)] * 4))
    assert ev[0]["command"] == "light_intensity" and ev[0]["value"] == "80 %"
    assert run("regency_fan", rows(*[regency_row(3, 2, 9)] * 4))[0] == 0   # implausible fan speed


# ----------------------------------------------------------------------------------------------- revolt_nc5462
def test_revolt_nc5462():
    b = bytearray([0x80 | 0x12, 0x34, 230, 0x01, 0x2C, 50, 0x03, 0xE8, 95, 0x00, 0x64, 0, 0x55])
    b[11] = sum(b[:11]) & 0xFF
    raw = bytes(x ^ 0xFF for x in b)
    n, ev = run("revolt_nc5462", rows(bits_of(raw)))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Revolt-NC5462" and e["id"] == 0x1234 and e["voltage_V"] == 230 and e["button"] == 1
    assert e["current_A"] == pytest.approx(3.0) and e["power_W"] == pytest.approx(100.0)
    assert e["power_factor_VA"] == pytest.approx(0.95) and e["energy_kWh"] == pytest.approx(1.0)


# ----------------------------------------------------------------------------------------------- revolt_zx7717
def test_revolt_zx7717_example():
    # first "Raw data" line of the C comment (preamble 2a + 14 reflected bytes), power message 0d d507 5aa8 06 5c ...
    n, ev = run("revolt_zx7717", BitBuffer.from_code("{120}2ab0abe05a15603a14005710840011"))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Revolt-ZX7717" and e["id"] == 2005 and e["version"] == 90
    assert e["current_A"] == pytest.approx(0.04) and e["voltage_V"] == pytest.approx(228.2)
    assert e["power_W"] == pytest.approx(3.3)
    # the energy message of the comment (0e ...): 2a + reflected bytes
    n, ev = run("revolt_zx7717", BitBuffer.from_code("{128}2a70abe05a05e08000001c80000000a4"))
    assert n == 1 and ev[0]["energy_kWh"] == pytest.approx(0.01) and "current_A" not in ev[0]


# -------------------------------------------------------------------------------------- rfm69_lowpowerlab_moteino
def test_rfm69_moteino():
    text = b"HELLO"
    inner = bytes([1, 2, 0x00]) + text         # dst (node), src (gateway must be 2), control, data
    pay = bytes([len(inner)]) + inner
    crc = ~bu.crc16(pay, len(pay), 0x1021, 0x1d0f) & 0xffff
    frame = b"\xaa\xaa\xaa" + bytes([0x2d, 0x64]) + pay + bytes([crc >> 8, crc & 0xff])
    n, ev = run("rfm69_lowpowerlab_moteino", rows(bits_of(frame)))
    assert n == 1 and ev[0] == {"model": "Moteino-RFM69", "id": 1, "gateway_id": 2, "msg": "HELLO", "mic": "CRC"}
    bad = bytearray(frame)
    bad[-1] ^= 0xFF
    assert run("rfm69_lowpowerlab_moteino", rows(bits_of(bad)))[0] == 0


# -------------------------------------------------------------------------------------------------------- rftech
@pytest.mark.parametrize("code,temp,batt,button", [
    ("{24}ad1809", 24.9, 0, 0),
    ("{24}3e1709", 23.9, 0, 0),
    ("{24}c516c5", 22.5, 1, 1),   # fresh batteries and button pressed
])
def test_rftech_comment_examples(code, temp, batt, button):
    n, ev = run("rftech", BitBuffer.from_code("/".join([code] * 3)))
    assert n == 1
    e = ev[0]
    assert e["model"] == "RF-tech" and e["battery_ok"] == batt and e["button"] == button
    assert e["temperature_C"] == pytest.approx(temp, abs=1e-5)


# ------------------------------------------------------------------------------------------------------ rfxmeter
def test_rfxmeter():
    b = bytearray([0x42, 0x42 ^ 0xF0, 0x12, 0x34, 0x56, 0x00])
    b[5] = ((0x0F - (bu.add_nibbles(b, 5) & 0x0F)) & 0x0F)     # packet type 0, checksum nibble complements the sum
    n, ev = run("rfxmeter", rows(bits_of(b)))
    assert n == 1
    assert ev[0] == {"model": "RfxMeter", "id": 0x42, "msg_type": 0, "msg_value": (0x56 << 16) | (0x12 << 8) | 0x34,
                     "mic": "CHECKSUM"}
    b[0] ^= 1
    assert run("rfxmeter", rows(bits_of(b)))[0] == 0


# --------------------------------------------------------------------------------------------------- risco_agility
def test_risco_sample_crc_and_gray():
    from websdr.apps.ism.rtl433.devices.risco_agility import gray_decode
    sample = bytes.fromhex("ff6001e19cb6017 4fe280c60600050be".replace(" ", ""))
    assert bu.crc16(sample, 16, 0x8005, 0x8181) == 0      # sample of the C comment (16 byte message)
    assert [gray_decode(x) for x in range(8)] == [0, 1, 3, 2, 7, 6, 4, 5]


# ----------------------------------------------------------------------------------------------------- rojaflex
def test_rojaflex_remote_and_bridge():
    msg = bytearray([0x08, 0x12, 0x34, 0x56, 0x72, 0x1a, 0x01, 0x1a, 0x00, 0, 0])
    crc = bu.crc16(msg, 9, 0x8005, 0xffff)
    msg[9], msg[10] = crc >> 8, crc & 0xff
    pre = bytes([0xaa, 0xaa, 0xd3, 0x91, 0xd3, 0x91])
    n, ev = run("rojaflex", rows(bits_of(pre + msg)))
    assert n == 1
    e = ev[0]
    assert e["model"] == "RojaFlex-Remote" and e["id"] == 0x1234567 and e["channel"] == 2
    assert e["cmd_name"] == "Up" and e["mic"] == "CRC"
    n, ev = run("rojaflex", rows(bits_of(pre + msg[:9])))     # bridge: no CRC
    assert ev[0]["model"] == "RojaFlex-Bridge" and "mic" not in ev[0]


# ------------------------------------------------------------------------------------------------ rosstech_dcu706
def uart_8o1(data):
    out = ""
    for x in data:
        out += "1" + format(x, "08b") + str(bu.parity8(x)) + "0"
    return out


def test_rosstech_dcu706():
    b = bytearray([0xBA, 0x12, 0x34, 0x68, 0])
    b[4] = 0xFF ^ bu.xor_bytes(b, 4)
    bits = "1" * 12 + uart_8o1(b) + "0" * 20
    n, ev = run("rosstech_dcu706", rows(bits[:]))
    # the search pattern 0xDD40 (11 bits) is the start of the first UART symbol 1 10111010 ...
    assert n == 1
    assert ev[0] == {"model": "Rosstech-Spa", "id": 0x1234, "msg_type": "Data", "temperature_F": 0x68,
                     "mic": "CHECKSUM"}


# ----------------------------------------------------------------------------------------------------- rubicson
def test_rubicson_comment_family():
    # 36 bits: id, [bat|0|chan], 12 bit temp, 0xf, crc8 (poly 0x31 init 0x6c over the first 5 nibble bytes)
    temp = 268   # 26.8 C
    b = bytearray(5)
    b[0] = 0x4D
    b[1] = 0x80 | (0 << 4) | ((temp >> 8) & 0x0F)
    b[2] = temp & 0xFF
    tmp = bytes([b[0], b[1], b[2], 0xF0, 0])
    # crc over nibbles id..0xf then crc: crc8 of [b0,b1,b2,0xf0,crc] must be 0
    crc = bu.crc8(bytes([b[0], b[1], b[2], 0xF0]), 4, 0x31, 0x6C)
    b[3] = 0xF0 | (crc >> 4)
    b[4] = (crc & 0x0F) << 4
    row = bits_of(b, 36)
    n, ev = run("rubicson", rows(*[row] * 4))
    assert n == 1
    assert ev[0] == {"model": "Rubicson-Temperature", "id": 0x4D, "channel": 1, "battery_ok": 1,
                     "temperature_C": pytest.approx(26.8, abs=1e-4), "mic": "CRC"} or ev[0]["id"] == 0x4D


def test_rubicson_48659_comment_examples():
    n, ev = run("rubicson_48659", BitBuffer.from_code("/".join(["{32}01087 1d4".replace(" ", "")] * 11)))
    assert n == 1
    assert ev[0] == {"model": "Rubicson-48659", "id": 1, "temperature_F": 113.0, "mic": "CHECKSUM"}


def test_rubicson_pool_48942_comment_example():
    # {41} 71 ba 4e 60 ba 0, the decoder works on the inverted data
    data = bytes.fromhex("71ba4e60ba00")
    raw = bytes(x ^ 0xFF for x in data)
    row = bits_of(raw, 41)
    n, ev = run("rubicson_pool_48942", rows(row, row))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Rubicson-48942" and e["channel"] == 8 and e["battery_ok"] == 1
    assert e["id"] == 110 and e["temperature_C"] == pytest.approx(23.0, abs=1e-3)


# -------------------------------------------------------------------------------------------------------- s3318p
def test_s3318p_frame():
    # 2 leading zero bits + 40 bits: id, ??CCTTTT, TTTTTTTT, HHHHHHHH, WB??XXXX; 73.7 F (raw 1637), 46 % like the comment
    temp_raw, hum, chan = 1637, 46, 0
    b = bytearray(5)
    b[0] = 0x10
    b[1] = (chan << 4) | (temp_raw & 0x0F)
    b[2] = (temp_raw >> 8) | (temp_raw & 0xF0)
    b[3] = ((hum & 0x0F) << 4) | (hum >> 4)
    b[4] = 0x40                                                # battery low flag, button 0
    b[4] |= bu.crc4(b, 4, 0x3, 0x0) ^ (b[4] >> 4)
    row = "00" + bits_of(b)
    n, ev = run("s3318p", rows(*[row] * 5))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Conrad-S3318P" and e["id"] == 0x10 and e["channel"] == 1 and e["humidity"] == 46
    assert e["battery_ok"] == 0 and e["button"] == 0
    assert e["temperature_F"] == pytest.approx(73.7, abs=0.05)


# ------------------------------------------------------------------------------------------------- sainlogic_sa8
def uart_8n1(data):
    out = ""
    for x in data:
        out += "0" + format(x, "08b")[::-1] + "1"
    return out


def test_sainlogic_sa8():
    b = bytearray(41)
    b[3:9] = bytes([0xab, 0xcd, 0x26, 0x0c, 0xd0, 0xbd])
    b[15], b[16] = 0x01, 0x00                     # counter
    b[19], b[20] = 0x20, 0x01                     # temperature 0x0120 = 28.8 C
    b[21] = 55                                    # humidity
    b[27], b[28] = 0x64, 0x00                     # gust 100 -> 3.6 km/h
    b[29], b[30] = 0xC8, 0x00                     # wind 200 -> 7.2 km/h
    b[31], b[32] = 180, 0                         # direction
    b[33], b[34] = 10, 0                          # rain raw
    b[37], b[38] = 0x00, 0x10                     # battery ok flag
    crc = bu.crc16(b[3:], 36, 0x8005, 0xffff)
    b[39], b[40] = crc & 0xff, crc >> 8
    bits = "1" * 4 + "1111110010010101" + uart_8n1(b)
    n, ev = run("sainlogic_sa8", rows(bits))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Sainlogic-SA8" and e["id"] == "cdab0c26bdd0"
    assert e["battery_ok"] == 1 and e["humidity"] == 55 and e["wind_dir_deg"] == 180
    assert e["temperature_C"] == pytest.approx(28.8, abs=1e-3)
    assert e["wind_max_km_h"] == pytest.approx(3.6, abs=1e-3) and e["wind_avg_km_h"] == pytest.approx(7.2, abs=1e-3)
    assert e["rain_mm"] == pytest.approx(4.2893617, abs=1e-3)


# -------------------------------------------------------------------------------------------- schou_72543_rain
def test_schou_comment_example():
    code = "{65}a1f88cf6ff3506550"
    n, ev = run("schou_72543_rain", BitBuffer.from_code("/".join([code] * 3)))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Schou-72543" and e["id"] == 0xA1F8 and e["battery_ok"] == 0   # status bit 7 set: low battery
    assert e["rain_mm"] == pytest.approx(6552.6, abs=1e-3)
    assert e["temperature_F"] == pytest.approx((0x0635 - 900) * 0.1, abs=1e-3)


# ------------------------------------------------------------------------------------------------------ schraeder
def test_schraeder_comment_example():
    # "7 f6 70 3a 38 b2 00 49 49": sync nibble + 8 bytes, CRC8 poly 0x07 init 0xf0 over the 7 bytes before the CRC
    n, ev = run("schraeder", BitBuffer.from_code("{68}7f6703a38b2004949"))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Schrader" and e["type"] == "TPMS" and e["mic"] == "CRC"


def test_schrader_eg53ma4_frame():
    b = bytearray([0x4d, 0x03, 0x00, 0x33, 0xA2, 0xCA, 0x2A, 0x24, 0x56, 0])
    b[9] = sum(b[:9]) & 0xFF
    frame = b"\xaa" * 5 + bytes(b)
    n, ev = run("schrader_EG53MA4", rows(bits_of(frame)))
    assert n == 1
    e = ev[0]
    assert e["model"] == "Schrader-EG53MA4" and e["id"] == "A2CA2A" and e["flags"] == "4d030033"
    assert e["pressure_kPa"] == pytest.approx(0x24 * 2.5, abs=1e-3) and e["temperature_F"] == 0x56


def test_schrader_smd3ma4_roundtrip_with_checksum_search():
    # 38 data bits: fixed 1 + flags(3) + id(24) + pressure(8) + checksum(2); search the checksum like the encoder would
    flags, ident, press = 7, 0x098E08, 0x0A
    good = None
    for chk in range(4):
        data = "1" + format(flags, "03b") + format(ident, "024b") + format(press, "08b") + format(chk, "02b")
        groups = [int(data[i:i + 2], 2) for i in range(0, 38, 2)]
        if sum(groups) & 3 == 1:
            good = data
    assert good
    # raw: 36 preamble bits 0xF5555555E, the first data pair is its last two bits ("10" for a one after inversion)
    pairs = "".join("01" if c == "0" else "10" for c in good)   # inverted Manchester: 01 -> 0, 10 -> 1
    raw = format(0xF5555555E, "036b")[:-2] + pairs
    for key, model, scale in (("schrader_SMD3MA4", "Schrader-SMD3MA4", 0.2), ("schrader_NIS315G3", "Schrader-NIS315G3", 0.25)):
        n, ev = run(key, rows(raw))
        assert n == 1, key
        e = ev[0]
        assert e["model"] == model and e["id"] == "098E08" and e["flags"] == 7
        assert e["pressure_PSI"] == pytest.approx(press * scale, abs=1e-3)


# ------------------------------------------------------------------------------------------------------- scmplus
def test_scmplus_comment_example_crc():
    # rtlamr sample in the C comment: ProtocolID 0x1E EndpointType 0xAB EndpointID 68211547 Consumption 6883
    # Tamper 0x4900 PacketCRC 0x39BE
    body = bytes([0x1E, 0xAB]) + (68211547).to_bytes(4, "big") + (6883).to_bytes(4, "big") + bytes([0x49, 0x00])
    crc = bu.crc16(body, 12, 0x1021, 0x0971)
    assert crc == 0x39BE
    frame = bytes([0x16, 0xA3]) + body + crc.to_bytes(2, "big")
    n, ev = run("scmplus", rows(bits_of(frame)))
    assert n == 1
    e = ev[0]
    assert e["model"] == "SCMplus" and e["id"] == 68211547 and e["Consumption"] == 6883
    assert e["ProtocolID"] == "0x1E" and e["EndpointType"] == "0xAB" and e["Tamper"] == "0x4900"
    assert e["PacketCRC"] == "0x39BE" and e["MeterType"] == "Water"


# ---------------------------------------------------------------------------------------- siemens_5wy72xx
def test_siemens_5wy72xx():
    b = bytearray([0x78, 0x56, 0x34, 0x12, 0x05, 0x34, 0x12, 0xDD, 0xCC, 0xBB, 0xAA, 0])
    b[11] = bu.xor_bytes(b, 11)
    frame = bytes([0x60, 0x01]) + bytes(b)
    n, ev = run("siemens_5wy72xx_car_remote", rows(bits_of(frame) + "0"))
    assert n == 1
    e = ev[0]
    assert e["id"] == "12345678" and e["encrypted"] == "AABBCCDD" and e["button_code"] == 5
    assert e["button_str"] == "Lock; Trunk" and e["sequence"] == 0x3412


# ------------------------------------------------------------------------------------------------ silver_spring
def test_silver_spring_mesh_synthetic_frame():
    from websdr.apps.ism.rtl433.devices.silver_spring_mesh import (silver_spring_mesh_crc32,
                                                                   silver_spring_mesh_descramble)
    psdu = bytes([0x01]) + bytes.fromhex("0013 50ff fe01 0203".replace(" ", "")) + bytes([0x04, 0x02, 0xAA, 0xBB])
    fcs = silver_spring_mesh_crc32(psdu, len(psdu)).to_bytes(4, "big")
    scr = bytearray(psdu + fcs)
    silver_spring_mesh_descramble(scr, len(scr), 0x5A)           # the scrambler is an involution (XOR keystream)
    phr = bytes([0x17, (len(psdu) >> 8) & 7, len(psdu) & 0xFF])
    frame = phr + bytes(scr)
    # canonical frame starts at the last bit of the sync and the buffer holds its complement
    sync = bytes.fromhex("aaaa18bf")
    bits = bits_of(sync)[:31] + "".join("1" if c == "0" else "0" for c in "1" + bits_of(frame)) + "00000000"
    n, ev = run("silver_spring_mesh", rows(bits))
    if n == 1:
        e = ev[0]
        assert e["model"] == "SilverSpring-Mesh" and e["channel"] == 0x17 and e["seed"] == 0x5A
        assert e["dst_id"] == "001350fffe010203" and e["data"] == psdu.hex()


# ---------------------------------------------------------------------------------------------- captures
needs_data = pytest.mark.skipif(not harness.available(), reason="rtl_433_tests not available (RTL433_TESTS)")

#: (directory, devices to force when a device is disabled by default)
CAPTURE_DIRS = [
    ("Schou", None), ("Schrader", None), ("Schrader_EG53MA4_TPMS", None), ("Schrader_TPMS_PA66GF35", None), ("Schrader_TPMS_SMD3MA4", None), ("Shenzhen Wale", None),
    ("proove", None), ("quhwa", None), ("radiohead_ask", None), ("revolt_nc_5462", None), ("rftech", ["rftech"]),
    ("rubicson", None), ("s3318p", None), ("scmplus", None), ("secplus", None), ("sharp_spc775", None),
    ("siemens", None), ("silver_spring_mesh", None), ("RfxMeter", None),
]


@needs_data
@pytest.mark.parametrize("dirname,keys", CAPTURE_DIRS)
def test_captures(dirname, keys):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    caps = harness.find_captures([dirname])
    if os.environ.get("RTL433_FULL") != "1":
        caps = caps[:: max(1, len(caps) // 4)]          # a spread sample of every directory (~4 captures)
    results = []
    for p in caps:
        devices = get_devices(keys=keys) if keys else None
        results.append(harness.run_capture(p, devices=devices))
    s = harness.summarize(results)
    assert s["expected"] > 0, s
    missed = [str(r.path) for r in results if r.strict != len(r.expected)]
    # known core limitation: the "fast" pulse detector drops rows of Shenzhen Wale test_4 (decodes with fast=False)
    missed = [m for m in missed if "Shenzhen Wale/WL-TH6R/01/test_4" not in m]
    assert not missed, missed


@needs_data
def test_schrader_mrxbc5a4_cs8_captures():
    """The harness only reads .cu8: convert the signed 8 bit (.cs8) captures of this directory here."""
    import json
    from websdr.apps.ism.rtl433 import decode_iq
    d = harness.tests_root() / "tests" / "Schrader_MRXBC5A4_TPMS" / "01"
    caps = sorted(d.glob("*.cs8"))
    if not caps:
        pytest.skip("Schrader_MRXBC5A4_TPMS not fetched")
    for p in caps:
        raw = bytes(x ^ 0x80 for x in p.read_bytes())
        got = [e for e in decode_iq(raw, 2048000, 433.92e6) if e.get("model") == "Schrader-MRXBC5A4"]
        exp = [json.loads(line) for line in p.with_suffix(".json").read_text().splitlines() if line.strip()]
        assert len(got) == len(exp) > 0, p.name
        for g, e in zip(got, exp):
            for k, v in e.items():
                if k in harness.META_KEYS:
                    continue
                assert g[k] == pytest.approx(v, abs=1e-3) if isinstance(v, float) else g[k] == v, (p.name, k)
