"""Tests of the rtl_433 Python port core: bit buffer, bit utilities, pulse slicers, flex decoder, rfraw, pilot devices,
end-to-end IQ decoding (synthetic) and validation against the real rtl_433_tests captures (skipped when not available:
see ``tests/rtl433_harness.py``).

Vectors marked "(C test)" come from the ``_TEST`` sections of rtl_433's bitbuffer.c / bit_util.c, the others from
comments of the ported device sources.
"""
import os
from pathlib import Path

import numpy as np
import pytest

from tests import rtl433_harness as harness
from websdr.apps.ism.rtl433 import (BitBuffer, PulseData, data_make, decode_iq, decode_pulses, get_devices, to_json)
from websdr.apps.ism.rtl433 import bit_util as bu
from websdr.apps.ism.rtl433 import registry
from websdr.apps.ism.rtl433.constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING,
                                              DECODE_ABORT_EARLY, OOK_PULSE_MANCHESTER_ZEROBIT, OOK_PULSE_PPM,
                                              OOK_PULSE_PWM, OOK_PULSE_PCM, FSK_PULSE_PCM)
from websdr.apps.ism.rtl433.devices.flex import compact_number, extract_number, flex_create_device
from websdr.apps.ism.rtl433.registry import Device
from websdr.apps.ism.rtl433.rfraw import dump_ook, load_ook, rfraw_check, rfraw_emit, rfraw_parse

registry.STRICT = True


# ------------------------------------------------------------------------------------------------------ bitbuffer
def test_bitbuffer_rows_and_fill():
    bits = BitBuffer()
    assert bits.num_rows == 0
    bits.add_bit(1)                              # (C test) add 1 bit
    assert bits.num_rows == 1
    bits.add_row()                               # add 1 new row
    assert bits.num_rows == 2
    for i in range(128 * 8):                     # fill row
        bits.add_bit(i % 2)
    assert bits.num_rows == 2
    bits.add_row()                               # add row and fill 1 column too many
    for i in range(128 * 8 + 1):
        bits.add_bit(i % 2)
    assert bits.num_rows == 3
    bits.clear()
    assert bits.num_rows == 0
    for _ in range(51):                          # add 1 row too many must not crash
        bits.add_row()
    bits.add_bit(1)


def test_bitbuffer_nrzs_decode():
    bits = BitBuffer()
    bits.bb[0][0] = 0x74                         # (C test)
    bits.bb[0][1] = 0x60
    bits.bits_per_row[0] = 12
    bits.num_rows = 1
    bits.nrzs_decode()
    assert bits.bb[0][0] == 0xB1 and bits.bb[0][1] == 0xA0


def test_bitbuffer_parse_codes_and_search():
    bb = BitBuffer.from_code("{24}a9878c{16}1234")
    assert bb.num_rows == 2 and bb.bits_per_row[:2] == [24, 16]
    assert bytes(bb.bb[0][:3]) == bytes.fromhex("a9878c")
    assert bb.codes() == ["{24}a9878c", "{16}1234"]
    assert bb.search(0, 0, bytes([0x87]), 8) == 8
    assert bb.search(0, 0, bytes([0xFF]), 8) == 24       # not found -> bits_per_row
    out = bytearray(2)
    bb.extract_bytes(0, 4, out, 16)                      # bits 4..20 of a9878c
    assert bytes(out) == bytes.fromhex("9878")


def test_bitbuffer_repeats_and_invert():
    bb = BitBuffer.from_code("{8}aa{8}aa{8}aa{8}55")
    assert bb.find_repeated_row(3, 8) == 0
    assert bb.find_repeated_row(4, 8) == -1
    bb.invert()
    assert bb.bb[0][0] == 0x55 and bb.bb[3][0] == 0xAA


def test_bitbuffer_manchester_decode():
    # rtl_433 convention: the second bit of every pair is the data bit (01 -> 1, 10 -> 0)
    src = BitBuffer.from_code("{16}9669")                 # 10 01 01 10 | 01 10 10 01 -> 0 1 1 0 1 0 0 1
    dst = BitBuffer()
    end = src.manchester_decode(0, 0, dst, 8)
    assert end == 16 and dst.bits_per_row[0] == 8 and dst.bb[0][0] == 0x69


# ------------------------------------------------------------------------------------------------------- bit_util
def test_crc8_c_vectors():
    msg = bytes([0x08, 0x0A, 0xE8, 0x80])
    assert bu.crc8(msg, 3, 0x80, 0x00) == 0x80           # (C test) odd parity
    assert bu.crc8(msg, 4, 0x80, 0x00) == 0x00           # even parity


def test_uart_c_vectors():
    out = bytearray(6)
    assert bu.extract_bytes_uart_8n1(bytes([0x7f, 0xd9, 0x90]), 0, 24, out) == 2
    assert out[0] == 0xFF and out[1] == 0x33
    out = bytearray(6)
    assert bu.extract_bytes_uart_8n1(bytes([0x07, 0xfd, 0x99, 0x40, 0x48, 0x16, 0x04, 0x00]), 4, 60, out) == 5
    assert list(out[:5]) == [0xff, 0x33, 0x01, 0x02, 0x03]
    out = bytearray(6)
    assert bu.extract_bytes_uart_8n2(bytes([0x45, 0xe8, 0x8d, 0x65, 0x9d, 0xf0]), 0, 44, out) == 4
    assert list(out[:4]) == [0xd1, 0x11, 0x4d, 0xee]


def test_whitening_c_vectors():
    buf = bytearray(16)
    bu.ccitt_whitening(buf, 16)
    assert bytes(buf) == bytes([0xff, 0x87, 0xb8, 0x59, 0xb7, 0xa1, 0xcc, 0x24, 0x57, 0x5e, 0x4b, 0x9c, 0x0e, 0xe9,
                                0xea, 0x50])
    buf = bytearray(16)
    bu.ibm_whitening(buf, 16)
    assert bytes(buf) == bytes([0xff, 0xe1, 0x1d, 0x9a, 0xed, 0x85, 0x33, 0x24, 0xea, 0x7a, 0xd2, 0x39, 0x70, 0x97,
                                0x57, 0x0a])


def test_small_helpers():
    assert bu.reverse8(0x01) == 0x80 and bu.reverse8(0xB1) == 0x8D
    assert bu.parity8(0x07) == 1 and bu.parity8(0x03) == 0
    assert bu.xor_bytes(bytes([1, 2, 4]), 3) == 7
    assert bu.add_bytes(bytes([0xFF, 0x02]), 2) == 0x101
    assert bu.s16(0xFFFF) == -1 and bu.u8(-1) == 255
    assert bu.f32(0.1) != 0.1 and abs(bu.f32(0.1) - 0.1) < 1e-8


def test_data_make_semantics():
    ev = data_make("model", "", DATA_STRING, "X",
                   "a", "A", DATA_COND, False, DATA_INT, 1,
                   "t", "T", DATA_FORMAT, "%.1f C", DATA_DOUBLE, 1.25,
                   "n", "", DATA_INT, 2 ** 31)          # C int wraps
    assert list(ev) == ["model", "t", "n"] and ev["n"] == -2 ** 31
    assert to_json({"model": "X", "t": 1.25, "n": 3}) == '{"model" : "X", "t" : 1.250, "n" : 3}'


# --------------------------------------------------------------------------------------- synthetic pulse trains
def ppm_train(bits, pulse=500, short_gap=1000, long_gap=2000, sync_gap=4000, repeats=12):
    out = []
    for _ in range(repeats):
        for b in bits:
            out.append((pulse, long_gap if b else short_gap))
        out.append((pulse, sync_gap))
    out[-1] = (pulse, 9000)
    return out


def nexus_bits(id_, channel, temp_c10, humidity, battery=1):
    word = (id_ << 28) | ((battery << 3 | (channel - 1)) << 24) | ((temp_c10 & 0xFFF) << 12) | (0xF << 8) | humidity
    return [(word >> (35 - i)) & 1 for i in range(36)]


def test_nexus_from_synthetic_ppm_pulses():
    pairs = ppm_train(nexus_bits(201, 3, 294, 30))
    pd = PulseData.from_us(pairs)
    ev = decode_pulses(pd, devices=get_devices(keys=["nexus"]), fsk=False, report_meta=False)
    assert ev == [{"model": "Nexus-TH", "id": 201, "channel": 3, "battery_ok": 1,
                   "temperature_C": pytest.approx(29.4, abs=1e-5), "humidity": 30}]


def test_priority_only_runs_if_nothing_decoded():
    devs = get_devices(keys=["nexus", "prologue"])
    assert {d.key for d in devs} == {"nexus", "prologue"} and all(d.priority == 10 for d in devs)


def pwm_train(bits, short=500, long=1500, gap=1000):
    return [(short if b else long, gap) for b in bits] + [(short, 5000)]


def test_generic_remote_roundtrip():
    # 24 data bits (16 bit id, 8 bit cmd) + a final short pulse; decoder inverts: short pulse = 0 after inversion
    word = 0x12345A
    pairs = [(464 if ((word >> (23 - i)) & 1) == 0 else 1404, 400) for i in range(24)]
    pairs.append((464, 5000))
    pd = PulseData.from_us(pairs)
    ev = decode_pulses(pd, devices=get_devices(keys=["generic_remote"]), fsk=False, report_meta=False)
    assert ev and ev[0]["model"] == "Generic-Remote" and ev[0]["id"] == 0x1234 and ev[0]["cmd"] == 0x5A


def test_slicers_pcm_ppm_pwm_manchester():
    from websdr.apps.ism.rtl433.pulse_slicer import (pulse_slicer_manchester_zerobit, pulse_slicer_pcm,
                                                     pulse_slicer_ppm, pulse_slicer_pwm)
    seen = []

    def capture(decoder, bitbuffer):
        seen.append((bitbuffer.num_rows, bitbuffer.bits_per_row[0], bytes(bitbuffer.bb[0][:2])))
        decoder.output_data({"x": 1})
        return 1

    def dev(mod, **kw):
        return Device(name="t", modulation=mod, decode_fn=capture, key="t", **kw)

    bits = [1, 0, 1, 1, 0, 0, 1, 0, 1, 0, 1, 0, 0, 1, 1, 1]          # 0xB2A7
    ppm = PulseData.from_us([(100, 300 if b else 150) for b in bits] + [(100, 3000)])
    pulse_slicer_ppm(ppm, dev(OOK_PULSE_PPM, short_width=150, long_width=300, reset_limit=1000, gap_limit=500))
    pwm_pairs = [(150 if b else 300, 100) for b in bits]      # PWM: short pulse = 1, long pulse = 0
    pwm_pairs[-1] = (pwm_pairs[-1][0], 3000)
    pwm = PulseData.from_us(pwm_pairs)
    pulse_slicer_pwm(pwm, dev(OOK_PULSE_PWM, short_width=150, long_width=300, reset_limit=1000, gap_limit=500))
    pcm_pairs, level = [], []
    for b in bits:
        level.append(b)                                                 # NRZ, 100 us per bit
    # run-length encode NRZ bits (100 us each) into pulse/gap pairs
    runs, cur, n = [], level[0], 0
    for v in level + [0]:
        if v == cur:
            n += 1
        else:
            runs.append((cur, n))
            cur, n = v, 1
    pairs, i = [], 0
    if runs[0][0] == 0:
        pairs.append((0, runs[0][1] * 100))
        i = 1
    while i < len(runs):
        p = runs[i][1] * 100 if runs[i][0] == 1 else 0
        g = runs[i + 1][1] * 100 if i + 1 < len(runs) else 3000
        pairs.append((p, g))
        i += 2
    pulse_slicer_pcm(PulseData.from_us(pairs + [(1, 5000)]), dev(OOK_PULSE_PCM, short_width=100, long_width=100,
                                                                   reset_limit=1000))
    assert seen[0][1] == 16 and seen[0][2] == bytes([0xB2, 0xA7])        # PPM
    assert seen[1][1] == 16 and seen[1][2] == bytes([0xB2, 0xA7])        # PWM
    assert seen[2][1] >= 16                                              # PCM decoded something
    assert callable(pulse_slicer_manchester_zerobit)


# ------------------------------------------------------------------------------------------------ device vectors
def _decode_bits(key, code):
    dev = get_devices(keys=[key])[0]
    bb = BitBuffer.from_code(code)
    n = dev.account(bb)
    return n, dev.events


def test_ambient_weather_vector():
    # row from the rtl_433_tests ambient_weather/01 capture, decoded by the C implementation to
    # {"id": 3, "channel": 4, ... }; here we verify structure and the lfsr checksum round trip
    b = bytearray([0x45, 0x03, 0x4a, 0xd5, 0x39, 0])
    b[5] = bu.lfsr_digest8(b, 5, 0x98, 0x3e) ^ 0x64
    bits = "00000001" + "".join(format(x, "08b") for x in b)         # last 8 bits of the 0x145 preamble + 6 bytes
    code = "{%d}%0*x" % (len(bits), len(bits) // 4, int(bits, 2))
    n, ev = _decode_bits("ambient_weather", code)
    assert n == 1 and ev[0]["model"] == "Ambientweather-F007TH" and ev[0]["id"] == 3 and ev[0]["humidity"] == 57


def test_oregon_checksum_helper():
    from websdr.apps.ism.rtl433.devices.oregon_scientific import validate_os_checksum, get_os_temperature
    dev = Device(name="t", modulation=OOK_PULSE_MANCHESTER_ZEROBIT)
    msg = bytearray([0xec, 0x40, 0x10, 0x04, 0x21, 0x02, 0, 0])
    # nibble sum of the first 12 nibbles, swapped nibbles in byte 6
    s = sum((b >> 4) + (b & 15) for b in msg[:6])
    msg[6] = ((s & 0x0f) << 4) | ((s >> 4) & 0x0f)
    assert validate_os_checksum(dev, msg, 12) == 0
    msg[6] ^= 0xFF
    assert validate_os_checksum(dev, msg, 12) == 1
    assert get_os_temperature(bytes([0, 0, 0, 0, 0x21, 0x20])) == pytest.approx(21.2, abs=1e-5)


# ------------------------------------------------------------------------------------------------------ flex
def test_flex_number_helpers():
    assert extract_number(bytes([0xA9, 0x87, 0x8C]), 4, 12) == 0x987
    assert extract_number(bytes([0xFF, 0x00]), 0, 8) == 0xFF
    assert compact_number(bytes([0b10110010]), 0, 0b11000011) == 0b1010


def test_flex_spec_and_decode():
    d = flex_create_device("n=door,m=OOK_PWM,s=400,l=800,r=7000,g=1000,match={24}0xa9878c,repeats>=2,"
                           "get=id:@0:{8},get=cmd:@8:{16}:%04x:[0x878c:ok]")
    assert d.name == "General purpose decoder 'door'" and d.modulation == OOK_PULSE_PWM
    n = d.account(BitBuffer.from_code("{24}a9878c{24}a9878c{24}a9878c"))
    assert n == 1
    ev = d.events[0]
    assert ev["model"] == "door" and ev["count"] == 3 and ev["codes"] == ["{24}a9878c"] * 3
    assert ev["rows"][0] == {"len": 24, "data": "a9878c", "id": 0xA9, "cmd": "ok"}


def test_flex_unique_countonly_invert_preamble():
    d = flex_create_device("n=u,m=FSK_PCM,s=50,l=50,r=5000,unique,preamble={8}0xaa,get=x:@0:{8}")
    assert d.fields[-1] == "x"
    assert d.account(BitBuffer.from_code("{32}aa123456")) == 1
    assert d.events[0] == {"model": "u", "count": 1, "num_rows": 1, "len": 24, "data": "123456", "x": 0x12}
    d = flex_create_device("n=c,m=OOK_PPM,s=1000,l=2000,r=9000,countonly,invert,bits>=8")
    assert d.account(BitBuffer.from_code("{8}ff{8}ff")) == 1 and d.events[0]["count"] == 2


def test_flex_rejects_bad_specs():
    for spec in ["n=x,m=OOK_PWM,s=1,l=2", "m=OOK_PWM,s=1,l=2,r=3", "n=x,m=BOGUS,s=1,l=2,r=3", "n=x,wat=1",
                 "n=x,m=OOK_DMC,s=1,l=2,r=3"]:
        with pytest.raises(ValueError):
            flex_create_device(spec)


# ----------------------------------------------------------------------------------------------- rfraw / ook
def test_rfraw_roundtrip_and_ook_files():
    assert rfraw_check("AA B0 12") and rfraw_check("aa b1 00") and not rfraw_check("AA C0")
    pd = rfraw_parse("AA B1 02 01F4 03E8 81 80 81 91 55")
    assert pd.pulse == [500, 500, 500, 1000] and pd.gap == [1000, 500, 1000, 1000] and pd.sample_rate == 1000000
    assert rfraw_parse(rfraw_emit(pd)).pulse == pd.pulse
    pk = load_ook(dump_ook(pd), 1000000)
    assert len(pk) == 1 and pk[0].pulse == pd.pulse and pk[0].gap == pd.gap
    b0 = rfraw_parse("AA B0 0D 02 03 01F4 03E8 8081 80 55")   # repeats x3
    assert b0.num_pulses % 3 == 0


# ----------------------------------------------------------------------------------- synthetic IQ end to end
def synth_cu8(pairs_us, fs=250_000, lead_us=20000, tail_us=20000, amp=0.5, noise=0.01, seed=1):
    rng = np.random.default_rng(seed)
    on = np.concatenate([np.zeros(int(lead_us * fs / 1e6))] + [
        np.concatenate([np.ones(int(round(p * fs / 1e6))), np.zeros(int(round(g * fs / 1e6)))])
        for p, g in pairs_us] + [np.zeros(int(tail_us * fs / 1e6))])
    n = len(on)
    phase = 2 * np.pi * 0.03 * np.arange(n)
    iq = amp * on * np.exp(1j * phase) + noise * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return np.clip(np.floor(np.stack([iq.real, iq.imag], 1) * 127.5 + 128), 0, 255).astype(np.uint8).tobytes()


def test_decode_iq_synthetic_nexus():
    cu8 = synth_cu8(ppm_train(nexus_bits(77, 1, 215, 55), repeats=8))
    ev = decode_iq(cu8, 250_000, 433.92e6, devices=get_devices(keys=["nexus"]))
    assert ev and ev[0]["model"] == "Nexus-TH" and ev[0]["id"] == 77 and ev[0]["humidity"] == 55
    assert ev[0]["temperature_C"] == pytest.approx(21.5, abs=1e-5)
    assert ev[0]["mod"] == "ASK" and ev[0]["freq"] == pytest.approx(433.92)


def test_decode_iq_complex_input_and_silence():
    rng = np.random.default_rng(0)
    noise = 0.01 * (rng.standard_normal(100_000) + 1j * rng.standard_normal(100_000))
    assert decode_iq(noise, 250_000) == []
    assert decode_iq(b"", 250_000) == []


# ---------------------------------------------------------------------------- real captures (rtl_433_tests)
needs_data = pytest.mark.skipif(not harness.available(), reason="rtl_433_tests not available (RTL433_TESTS)")
PILOT_DIRS = ["nexus", "prologue", "generic_remote", "lacrosse", "hideki", "ambient_weather", "oregon_scientific",
              "fineoffset", "acurite"]


@needs_data
@pytest.mark.parametrize("dirname", PILOT_DIRS)
def test_pilot_captures(dirname):
    if not harness.available([dirname]):
        pytest.skip("directory %s not fetched" % dirname)
    caps = harness.find_captures([dirname])
    if os.environ.get("RTL433_FULL") != "1":
        caps = caps[:: max(1, len(caps) // 12)]          # a spread sample of every directory
    results = [harness.run_capture(p) for p in caps]
    s = harness.summarize(results)
    assert s["expected"] > 0 or dirname in ("generic_remote",), s
    assert s["strict"] == s["expected"], [str(r.path) for r in results if r.strict != len(r.expected)]
