"""Tests for the LoRa core: PHY coding chain, modulator, channel filter, streaming detector, demo traffic."""
from __future__ import annotations

import numpy as np
import pytest

from websdr.apps.lora import dsp, phy, synth

BW = 125000
FC = 868.1e6
RNG_SEED = 1234


def _payload(n, seed=0):
    return bytes(np.random.default_rng(seed).integers(32, 127, n, dtype=np.uint8))


def _detect(x, bw=BW, os_=2, sfs=range(7, 13), **kw):
    det = dsp.Detector(bw, bw * os_, sfs, t0=0, **kw)
    return det, det.process(x)


def _good(ev, pl):
    return [e for e in ev if e["decoded"] and e["decoded"]["ok"] and bytes.fromhex(e["decoded"]["payload_hex"]) == pl]


# ------------------------------------------------------------------------------------------------ PHY
def test_whitening_sequence_matches_open_implementation():
    w = phy.WHITENING
    assert len(w) == 255
    assert list(w[:16]) == [0xFF, 0xFE, 0xFC, 0xF8, 0xF0, 0xE1, 0xC2, 0x85, 0x0B, 0x17, 0x2F, 0x5E, 0xBC, 0x78, 0xF1, 0xE3]
    assert w[24] == 0x80 and w[25] == 0x01 and w[254] == 0x7F


def test_hamming_tables_match_open_implementation_luts():
    # gr-lora_sdr hamming_dec: codeword LUTs indexed by the bit-reversed data nibble
    lut8 = [0, 23, 45, 58, 78, 89, 99, 116, 139, 156, 166, 177, 197, 210, 232, 255]
    lut5 = [0, 24, 40, 48, 72, 80, 96, 120, 136, 144, 160, 184, 192, 216, 232, 240]
    rev4 = lambda v: int(f"{v:04b}"[::-1], 2)
    for idx in range(16):
        v = rev4(lut8[idx] >> 4)
        assert phy.hamming_encode(v, 4) == lut8[idx]
        v5 = rev4(lut5[idx] >> 4)
        assert phy.hamming_encode(v5, 1) == lut5[idx] >> 3


def test_header_checksum_and_crc_known_properties():
    h = phy.make_header(23, 1, True)
    assert h[0] == 1 and h[1] == 7 and h[2] == 0b0011
    assert phy.header_checksum(h[0], h[1], h[2]) == ((h[3] & 1) << 4 | h[4])
    assert phy.crc16_ccitt(b"123456789") == 0x31C3                       # CRC-16/XMODEM check value
    assert phy.payload_crc(b"a") is None
    p = b"hello world"
    assert phy.payload_crc(p) == phy.crc16_ccitt(p[:-2]) ^ p[-1] ^ (p[-2] << 8)


@pytest.mark.parametrize("sf,bw,length,cr,expected", [
    (7, 125000, 10, 1, 41.216),
    (12, 125000, 10, 1, 991.232),          # LDRO on
    (9, 125000, 20, 1, 185.344),
    (7, 250000, 10, 1, 20.608),
])
def test_airtime_known_values(sf, bw, length, cr, expected):
    assert phy.airtime_ms(sf, bw, length, cr=cr) == pytest.approx(expected, abs=0.01)


def test_airtime_options():
    base = phy.airtime_ms(7, BW, 10)
    assert phy.airtime_ms(7, BW, 10, crc=False) < base
    assert phy.airtime_ms(7, BW, 10, explicit=False) < base
    assert phy.airtime_ms(7, BW, 10, cr=4) > base
    assert phy.airtime_ms(7, BW, 10, preamble=12) == pytest.approx(base + 4 * 1.024)
    assert phy.airtime_ms(11, BW, 10, ldro=False) < phy.airtime_ms(11, BW, 10, ldro=True)


@pytest.mark.parametrize("sf", range(7, 13))
@pytest.mark.parametrize("cr", [1, 2, 3, 4])
def test_phy_roundtrip(sf, cr):
    rng = np.random.default_rng(sf * 10 + cr)
    for length in (1, 2, 7, 30, 255):
        pl = bytes(rng.integers(0, 256, length, dtype=np.uint8))
        for bw in (125000, 250000):
            for crc in (True, False):
                for ldro in (None, True, False):
                    syms = phy.encode_symbols(pl, sf, bw, cr, crc, True, ldro)
                    assert len(syms) == phy.n_frame_symbols(sf, length, cr, crc, True, ldro, bw)
                    assert all(0 <= s < 2 ** sf for s in syms)
                    r = phy.decode_packet(syms, sf, bw, ldro)
                    assert r["ok"] and r["header_ok"] and r["length"] == length and r["cr"] == cr
                    assert r["crc_present"] is crc and bytes.fromhex(r["payload_hex"]) == pl
                    assert r["corrected"] == 0
                    if crc and length >= 2:
                        assert r["crc_ok"] is True


def test_phy_implicit_header_roundtrip():
    pl = _payload(20)
    for sf in (7, 9, 12):
        syms = phy.encode_symbols(pl, sf, BW, 2, True, False)
        r = phy.decode_packet(syms, sf, BW, implicit={"length": 20, "cr": 2, "crc": True})
        assert r["ok"] and bytes.fromhex(r["payload_hex"]) == pl and r["explicit"] is False


def test_phy_error_correction_and_detection():
    pl = _payload(24, 5)
    sf = 8
    # CR 4/7 and 4/8 correct one flipped bit per codeword: flip one bit of one payload symbol
    for cr in (3, 4):
        syms = phy.encode_symbols(pl, sf, BW, cr, True)
        bad = list(syms)
        bad[12] ^= 1 << 5                                    # one interleaved bit -> one bit in one codeword
        r = phy.decode_packet(bad, sf, BW)
        assert r["ok"] and r["corrected"] >= 1 and bytes.fromhex(r["payload_hex"]) == pl
    # CR 4/5 only detects: payload damaged and CRC fails
    syms = phy.encode_symbols(pl, sf, BW, 1, True)
    bad = list(syms)
    bad[12] ^= 1 << 5
    r = phy.decode_packet(bad, sf, BW)
    assert not r["ok"] and (r["crc_ok"] is False or r["uncorrectable"] > 0)
    # header damaged beyond repair -> checksum fails
    bad = list(syms)
    for i in range(3):
        bad[i] = (bad[i] + 37 * (i + 1)) % 2 ** sf
    r = phy.decode_packet(bad, sf, BW)
    assert not r["ok"]
    assert phy.decode_packet(syms[:5], sf, BW) is None


def test_phy_truncated_packet_flagged():
    pl = _payload(40)
    syms = phy.encode_symbols(pl, 7, BW, 1, True)
    r = phy.decode_packet(syms[:20], 7, BW)
    assert r["header_ok"] and r["truncated"] and not r["ok"] and r["length"] == 40


def test_lorawan_parse():
    p = bytes([0x40]) + bytes.fromhex("DA1B0126") + bytes([0x80]) + (0x1234).to_bytes(2, "little") + bytes([7]) + b"\x01\x02\x03" + b"\xAA\xBB\xCC\xDD"
    lw = phy.parse_lorawan(p)
    assert lw["mtype"] == "UnconfirmedDataUp" and lw["devaddr"] == "26011BDA" and lw["fcnt"] == 0x1234
    assert lw["fport"] == 7 and lw["frm_payload_len"] == 3 and lw["adr"] is True and lw["uplink"] is True
    assert phy.parse_lorawan(b"Hello LoRa #0") is None
    jr = bytes([0x00]) + bytes(range(8)) + bytes(range(8, 16)) + b"\x05\x06" + b"\x00\x00\x00\x00"
    assert phy.parse_lorawan(jr)["mtype"] == "JoinRequest"
    r = phy.decode_packet(phy.encode_symbols(p, 7, BW, 1, True), 7, BW)
    assert r["lorawan"]["devaddr"] == "26011BDA"


# ------------------------------------------------------------------------------------------------ chirps / modulator
def test_chirp_helpers():
    for sf in (7, 12):
        u = dsp.upchirp(sf, BW, 2 * BW)
        assert len(u) == 2 ** sf * 2 and u.dtype == np.complex64
        assert np.allclose(np.abs(u), 1, atol=1e-5)
        assert np.allclose(dsp.downchirp(sf, BW, 2 * BW), np.conj(u))
        # up-chirp x down-chirp = DC
        assert np.allclose(u * dsp.downchirp(sf, BW, 2 * BW), 1, atol=1e-4)
    assert len(dsp.upchirp(8, BW, 1024000)) == int(round(256 * 1024000 / BW))       # non-integer oversampling


def test_modulate_symbol_is_a_tone_after_dechirp():
    sf, fs = 9, 2 * BW
    N = 2 ** sf
    syms = phy.encode_symbols(b"abcdef", sf, BW, 1, True)
    fr = synth.LoraFrame(syms, sf, BW)
    x = synth.render_frame(fr, fs)
    Ns = 2 * N
    first = int((fr.payload_start) * fs)
    for j in (0, 3, 9):
        w = x[first + j * Ns:first + (j + 1) * Ns]
        P = dsp.dechirp_spectrum(w, sf, os=2)
        assert int(P.argmax()) == syms[j]


# ------------------------------------------------------------------------------------------------ channel filter
def test_channel_filter_selects_and_rejects():
    fs_in = 1024000
    n = 400000
    t = np.arange(n) / fs_in
    cf = dsp.ChannelFilter(fs_in, 100e3, BW, 2)
    assert cf.fs_out == pytest.approx(250000.0)
    y = cf.process((np.exp(2j * np.pi * (100e3 + 20e3) * t) + 0.5 * np.exp(2j * np.pi * (-200e3) * t)).astype(np.complex64))
    assert len(y) == pytest.approx(n * 250000 / fs_in, abs=2200)
    y = y[2000:]
    F = np.fft.fft(y * np.hanning(len(y)))
    f = np.fft.fftfreq(len(y), 1 / cf.fs_out)
    assert abs(f[np.abs(F).argmax()] - 20e3) < 100
    out = np.abs(F) ** 2
    assert out[np.abs(f - 20e3) < 300].sum() > 1e4 * out[np.abs(f - 20e3) >= 3000].sum()
    # an adjacent 200 kHz channel is rejected by > 60 dB
    y2 = dsp.ChannelFilter(fs_in, 0, BW, 2).process(np.exp(2j * np.pi * 150e3 * t).astype(np.complex64))[3000:]
    assert 10 * np.log10(np.mean(np.abs(y2) ** 2)) < -60


@pytest.mark.parametrize("fs_in", [1024000, 1920000, 2400000])
def test_channel_filter_chunking_and_rates(fs_in):
    rng = np.random.default_rng(1)
    x = (rng.standard_normal(300001) + 1j * rng.standard_normal(300001)).astype(np.complex64)
    a = dsp.ChannelFilter(fs_in, -123456.0, BW, 2)
    one = a.process(x)
    b = dsp.ChannelFilter(fs_in, -123456.0, BW, 2)
    parts = np.concatenate([b.process(x[i:i + 7001]) for i in range(0, len(x), 7001)])
    n = min(len(one), len(parts))
    assert n > 0.9 * len(x) * 250000 / fs_in
    assert np.abs(one[:n] - parts[:n]).max() < 1e-4
    assert a.fs_out == pytest.approx(250000.0)


# ------------------------------------------------------------------------------------------------ detector
@pytest.mark.parametrize("sf", range(7, 13))
@pytest.mark.parametrize("cr", [1, 4])
def test_detector_roundtrip_all_sf(sf, cr):
    pl = _payload(17, sf)
    x = synth.modulate(pl, sf, BW, 2 * BW, cr=cr, lead_symbols=5.37, tail_symbols=6, cfo=-4321.0, snr_db=15, seed=sf)
    det, ev = _detect(x)
    assert len(ev) == 1
    e = ev[0]
    assert e["sf"] == sf and e["bw"] == BW and e["sync_word"] == 0x34 and e["preamble_syms"] in (8, 9)
    assert abs(e["cfo_hz"] - (-4321.0)) < 80
    assert e["decoded"]["ok"] and bytes.fromhex(e["decoded"]["payload_hex"]) == pl and e["decoded"]["cr"] == cr
    assert e["symbols"] == phy.encode_symbols(pl, sf, BW, cr, True)
    assert e["duration_ms"] == pytest.approx(phy.airtime_ms(sf, BW, 17, cr=cr, preamble=e["preamble_syms"]), rel=0.02)
    json_safe = {k: v for k, v in e.items() if k != "decoded"}
    import json
    json.dumps(json_safe)
    json.dumps(e["decoded"])
    assert det.last_packet_spectra.shape == (len(e["symbols"]), 2 ** sf)
    assert det.last_packet_spectra.dtype == np.float16
    assert int(det.last_packet_spectra[3].argmax()) == e["symbols"][3]


@pytest.mark.parametrize("bw,os_", [(250000, 2), (500000, 2), (125000, 1), (125000, 4)])
def test_detector_other_bandwidths_and_oversampling(bw, os_):
    pl = _payload(21, 3)
    x = synth.modulate(pl, 8, bw, os_ * bw, cr=2, lead_symbols=4.77, tail_symbols=5, cfo=0.1 * bw, snr_db=12, seed=3)
    _det, ev = _detect(x, bw, os_)
    assert len(_good(ev, pl)) == 1 and ev[0]["bw"] == bw


@pytest.mark.parametrize("cfo", [-20000.0, -9999.9, 0.0, 12345.0, 20000.0])
@pytest.mark.parametrize("lead", [2.01, 3.5, 7.77])
def test_cfo_and_timing_offsets(cfo, lead):
    for sf in (7, 10):
        pl = _payload(9, 11)
        x = synth.modulate(pl, sf, BW, 2 * BW, lead_symbols=lead, tail_symbols=4, cfo=cfo, snr_db=10, seed=5)
        _det, ev = _detect(x, sfs=[sf])
        assert len(_good(ev, pl)) == 1, (sf, cfo, lead)
        assert abs(ev[0]["cfo_hz"] - cfo) < 150


@pytest.mark.parametrize("sf,snr", [(7, -5), (8, -8), (9, -10), (10, -13), (11, -16), (12, -18)])
def test_sf_detection_and_decode_at_low_snr(sf, snr):
    """Minimum SNR (in the 125 kHz channel) at which the right SF is found and the packet decodes."""
    ok = det_ok = 0
    n = 8
    for t in range(n):
        pl = _payload(12, 100 + t)
        x = synth.modulate(pl, sf, BW, 2 * BW, lead_symbols=3 + t * 0.61, tail_symbols=6, cfo=(t - 4) * 4000.0, fc=FC,
                           snr_db=snr, seed=1000 * sf + t)
        _det, ev = _detect(x, freq_hz=FC)
        det_ok += any(e["sf"] == sf for e in ev)
        ok += len(_good(ev, pl)) == 1
        assert all(e["sf"] == sf for e in ev), "wrong SF reported"
    assert det_ok >= n - 1, f"detected {det_ok}/{n}"
    assert ok >= n - 2, f"decoded {ok}/{n}"


def test_sampling_clock_offset_is_tracked():
    for sf, ppm in ((12, 25.0), (9, -25.0), (7, 25.0)):
        pl = _payload(120 if sf < 12 else 60, 2)
        cfo = ppm * 1e-6 * FC
        x = synth.modulate(pl, sf, BW, 2 * BW, lead_symbols=5.5, tail_symbols=6, cfo=cfo, fc=FC, snr_db=10, seed=9)
        _det, ev = _detect(x, sfs=[sf], freq_hz=FC)
        assert len(_good(ev, pl)) == 1, (sf, ppm)


def test_header_fallback_without_valid_header_still_returns_symbols():
    sf = 9
    pl = _payload(15)
    x = synth.modulate(pl, sf, BW, 2 * BW, explicit=False, crc=False, lead_symbols=4, tail_symbols=12, snr_db=20, seed=2)
    _det, ev = _detect(x, sfs=[sf])
    assert len(ev) == 1 and ev[0]["sf"] == sf and len(ev[0]["symbols"]) >= 8
    assert ev[0]["decoded"] is None or ev[0]["decoded"]["header_ok"] is False
    r = phy.decode_packet(ev[0]["symbols"], sf, BW, implicit={"length": 15, "cr": 1, "crc": False})
    assert bytes.fromhex(r["payload_hex"]) == pl


def test_sync_word_filter():
    pl = _payload(8)
    x = synth.modulate(pl, 8, BW, 2 * BW, sync_word=0x12, lead_symbols=3, tail_symbols=5, snr_db=15, seed=1)
    _d, ev = _detect(x)
    assert len(ev) == 1 and ev[0]["sync_word"] == 0x12
    _d, ev = _detect(x, sync_word=0x34)
    assert ev == []
    _d, ev = _detect(x, sync_word=0x12)
    assert len(ev) == 1


def _stream(det, x, chunk):
    ev = []
    for i in range(0, len(x), chunk):
        ev += det.process(x[i:i + chunk])
    return ev


def test_chunked_streaming_equals_one_shot():
    parts = []
    for i, sf in enumerate((7, 9, 12, 8, 10)):
        parts.append(synth.modulate(_payload(10 + i, i), sf, BW, 2 * BW, cr=1 + i % 4, lead_symbols=2.5 + i * 0.37,
                                    tail_symbols=2, cfo=3000.0 * (i - 2), snr_db=6, seed=i))
    x = np.concatenate(parts)
    ref = _detect(x)[1]
    assert len(ref) == 5
    for chunk in (1, 3, 977, 4096, 20011, 99999):
        det = dsp.Detector(BW, 2 * BW, t0=0)
        ev = _stream(det, x, chunk) if chunk > 1 else _stream(det, x[:60000], 1)
        if chunk == 1:                                         # too slow for the whole stream: compare the first part
            ref_part = dsp.Detector(BW, 2 * BW, t0=0).process(x[:60000])
            assert [e["symbols"] for e in ev] == [e["symbols"] for e in ref_part]
            continue
        assert len(ev) == len(ref)
        for a, b in zip(ev, ref):
            assert a["symbols"] == b["symbols"] and a["sf"] == b["sf"] and a["t"] == b["t"]
            assert a["cfo_hz"] == pytest.approx(b["cfo_hz"], abs=1e-6) and a["decoded"] == b["decoded"]


def test_noise_only_has_no_false_packets_and_stats():
    rng = np.random.default_rng(5)
    for os_ in (1, 2):
        det = dsp.Detector(BW, os_ * BW, t0=0)
        n = 0
        for _ in range(60):
            x = ((rng.standard_normal(os_ * 32768) + 1j * rng.standard_normal(os_ * 32768)) * 0.01).astype(np.complex64)
            n += len(det.process(x))
        assert n == 0
    st = det.stats()
    assert st["noise_db"] == pytest.approx(10 * np.log10(2e-4), abs=1.0)
    assert st["activity"] < 0.05 and st["best_sf"] is None and st["cfo_hz"] is None
    assert set(st["sf_scores"]) == set(range(7, 13))


def test_stats_report_best_sf_while_receiving():
    sf = 10
    x = synth.modulate(_payload(20), sf, BW, 2 * BW, lead_symbols=2, tail_symbols=0, snr_db=10, seed=3)
    det = dsp.Detector(BW, 2 * BW, t0=0)
    det.process(x[:int(len(x) * 0.25)])                        # still inside the preamble / SFD
    st = det.stats()
    assert st["best_sf"] == sf and st["sf_confidence"] > 0.3
    assert st["sf_scores"][sf] > max(v for k, v in st["sf_scores"].items() if k != sf) + 5
    det.process(x[int(len(x) * 0.25):])
    st = det.stats()
    assert st["cfo_hz"] is not None and st["activity"] > 0.1


def test_live_lines_for_dechirp_view():
    sf = 9
    x = synth.modulate(_payload(10), sf, BW, 2 * BW, lead_symbols=4, tail_symbols=4, snr_db=20, seed=3)
    det = dsp.Detector(BW, 2 * BW, t0=0, collect_lines=True)
    det.view_sf = sf
    det.process(x)
    lines = det.pop_lines()
    assert len(lines) > 20 and all(s == sf and l.dtype == np.uint8 and len(l) == 2 ** sf for s, l in lines)
    assert det.pop_lines() == []


def test_two_packets_back_to_back_and_different_sf():
    a = synth.modulate(b"first packet", 7, BW, 2 * BW, lead_symbols=4, tail_symbols=1.5, snr_db=14, seed=1)
    b = synth.modulate(b"second packet", 11, BW, 2 * BW, lead_symbols=1.5, tail_symbols=4, snr_db=14, seed=2)
    _d, ev = _detect(np.concatenate([a, b]))
    assert [e["sf"] for e in ev] == [7, 11]
    assert [bytes.fromhex(e["decoded"]["payload_hex"]) for e in ev] == [b"first packet", b"second packet"]
    assert ev[1]["t"] > ev[0]["t"]


# ------------------------------------------------------------------------------------------------ demo traffic / full chain
def test_demo_is_pure_function_of_sample_index():
    demo = synth.LoraDemo(seed=7)
    fs, center = 1024000, 868.3e6
    n = 700000
    whole = demo.render(center, fs, np.arange(100000, 100000 + n))
    assert whole is not None and np.abs(whole).max() > 0.01
    parts = [demo.render(center, fs, np.arange(s, min(s + 99991, 100000 + n))) for s in range(100000, 100000 + n, 99991)]
    parts = [p if p is not None else np.zeros(99991, np.complex64) for p in parts]
    cat = np.concatenate(parts)[:n]
    assert np.allclose(cat, whole, atol=1e-6)
    other = synth.LoraDemo(seed=7).render(center, fs, np.arange(100000, 100000 + n))
    assert np.array_equal(other, whole)
    assert demo.render(100e6, fs, np.arange(0, 1000)) is None                  # nothing outside the band


def test_full_chain_demo_through_synthetic_device():
    from websdr.device import SyntheticDevice
    fs, center = 1024000, 868.3e6
    dev = SyntheticDevice(realtime=False)
    demo = synth.LoraDemo()
    dev.extra_signals.append(demo.render)
    dev.open(center, fs)
    chans = [(868.1e6, 7), (868.3e6, 9), (868.5e6, 12)]
    filt = [dsp.ChannelFilter(fs, f - center, BW, 2) for f, _ in chans]
    dets = [dsp.Detector(BW, filt[0].fs_out, range(7, 13), freq_hz=f, t0=0) for f, _ in chans]
    evs = [[] for _ in chans]
    secs = 16
    for _ in range(int(secs * fs / 65536)):
        x = dev.read(65536)
        for k in range(3):
            evs[k] += dets[k].process(filt[k].process(x))
    for k, (f, sf) in enumerate(chans):
        ch = demo.channels[k]
        n_exp = sum(1 for j in range(0, int(secs / ch.period) + 2)
                    if demo.packet(k, j)[0] + demo.packet(k, j)[1].duration < secs - 0.3)
        assert n_exp >= 1
        assert len(evs[k]) >= n_exp and all(e["sf"] == sf for e in evs[k])
        assert all(e["decoded"]["ok"] for e in evs[k])
        payloads = {demo.packet(k, j)[4] for j in range(0, int(secs / ch.period) + 2)}
        assert all(bytes.fromhex(e["decoded"]["payload_hex"]) in payloads for e in evs[k])
    lw = [e["decoded"]["lorawan"] for e in evs[0]]
    assert all(x and x["devaddr"] == "26011BDA" for x in lw)
