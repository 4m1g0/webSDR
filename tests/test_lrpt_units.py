"""Unit tests of the Meteor LRPT decoder stages with known vectors (no signal processing)."""
import hashlib

import numpy as np
import pytest
from scipy.fft import dctn

from websdr.apps.sat.lrpt import conv, framing, image, jpeg, rs
from websdr.apps.sat.lrpt.frontend import StreamResampler, rrc_taps


# ---- frame sync / randomiser -------------------------------------------------------------------------------------
def test_asm_value():
    assert framing.ASM_BYTES.hex() == "1acffc1d"
    assert conv.ASM == 0x1ACFFC1D


def test_derandomizer_sequence_matches_ccsds_vector():
    # CCSDS 131.0-B pseudo-randomiser x^8+x^7+x^5+x^3+1, all-ones seed: first bytes FF 48 0E C0 9A 0D 70 BC ...
    assert framing.PRAND[:16].tobytes().hex() == "ff480ec09a0d70bc8e2c93ada7b746ce"
    # the whole 255 byte period equals the table of the (real-signal tested) meteor_decoder (sha256 prefix)
    assert hashlib.sha256(framing.PRAND.tobytes()).hexdigest().startswith("6dac31e6759a3824")
    x = np.arange(1020, dtype=np.uint8)
    assert np.array_equal(framing.derandomize(framing.derandomize(x)), x)  # self inverse
    assert framing.derandomize(np.zeros(1020, np.uint8))[255] == 0xFF  # sequence repeats every 255 bytes


# ---- convolutional code ------------------------------------------------------------------------------------------
def test_conv_encoder_known_vectors():
    # a single 1 bit: G1 taps 0x4F (bits 0,1,2,3,6) and G2 taps 0x6D (bits 0,2,3,5,6) as the impulse response
    out = conv.encode(np.array([1] + [0] * 6, dtype=np.uint8))
    g1 = out[0::2].tolist()
    g2 = out[1::2].tolist()
    assert g1 == [1, 1, 1, 1, 0, 0, 1]  # 171 octal
    assert g2 == [1, 0, 1, 1, 0, 1, 1]  # 133 octal


def test_conv_encoded_asm_equals_meteor_decoder_correlation_word():
    # meteor_decoder (artlav) correlates the soft stream with the pattern 0xFCA2B63DB00D9794 = the encoded ASM
    # (with its soft-polarity convention: pattern bit set <=> our coded bit clear).  Bits after the first 12 are
    # independent of the unknown encoder state.
    coded = conv.encode(conv.bits_from_int(conv.ASM, 32))
    ref = np.array([(0xFCA2B63DB00D9794 >> (63 - i)) & 1 for i in range(64)], dtype=np.uint8)
    assert np.array_equal(coded[12:], 1 - ref[12:])


def test_nrzm_roundtrip():
    rng = np.random.default_rng(0)
    b = rng.integers(0, 2, 1000).astype(np.uint8)
    assert np.array_equal(conv.nrzm_decode(conv.nrzm_encode(b)), b)
    assert np.array_equal(conv.nrzm_decode(conv.nrzm_encode(b, 1), 1), b)


@pytest.mark.parametrize("snr_db", [6.0, 3.0])
def test_viterbi_roundtrip_and_ber(snr_db):
    rng = np.random.default_rng(1)
    bits = rng.integers(0, 2, 8192).astype(np.uint8)
    sym = 1.0 - 2.0 * conv.encode(bits).astype(np.float32)
    sigma = np.sqrt(1 / (2 * 10 ** (snr_db / 10)))
    soft = sym + rng.normal(0, sigma, len(sym)).astype(np.float32)
    out = conv.viterbi_stream(soft, 0, len(bits))
    ber = np.mean(out != bits)
    assert ber < (1e-3 if snr_db >= 6 else 2e-2)


def test_viterbi_noise_free_with_offset_and_erased_edges():
    rng = np.random.default_rng(2)
    bits = rng.integers(0, 2, 3000).astype(np.uint8)
    sym = 1.0 - 2.0 * conv.encode(bits).astype(np.float32)
    soft = np.concatenate([np.zeros(200, np.float32), sym])  # frame starts at soft index 200, nothing before it
    out = conv.viterbi_stream(soft, 200, 3000)
    assert np.array_equal(out, bits)
    batch = conv.viterbi_frames(soft, [200, 200 + 2 * 1000], 1000)
    assert np.array_equal(batch[0], bits[:1000]) and np.array_equal(batch[1], bits[1000:2000])


def test_asm_pattern_correlates_at_the_right_place():
    rng = np.random.default_rng(3)
    bits = np.concatenate([rng.integers(0, 2, 500), conv.bits_from_int(conv.ASM, 32), rng.integers(0, 2, 500)]).astype(np.uint8)
    soft = 1.0 - 2.0 * conv.encode(bits).astype(np.float32)
    c = np.correlate(soft, conv.ASM_PATTERN, mode="valid")
    assert int(np.argmax(c)) - conv.ASM_PATTERN_OFFSET == 2 * 500


# ---- Reed-Solomon ------------------------------------------------------------------------------------------------
def test_rs_generator_matches_meteor_decoder_table():
    # log of the 33 generator coefficients, from meteor_decoder ecc.pas (decodes real Meteor-M signals)
    ref = [0, 249, 59, 66, 4, 43, 126, 251, 97, 30, 3, 213, 50, 66, 170, 5, 24, 5, 170, 66, 50, 213, 3, 30, 97, 251,
           126, 43, 4, 66, 59, 249, 0]
    assert [rs.LOG[c] for c in rs.GEN] == ref


def test_rs_zero_data_gives_zero_parity_and_field_tables():
    cw = rs.encode_batch(np.zeros((1, 223), dtype=np.uint8))
    assert not cw.any()
    assert rs.EXP[8] == 0x87 and rs.EXP[254] == rs.gf_div(1, 2)  # x^8 = x^7+x^2+x+1
    assert all(rs.gf_mul(a, rs.gf_div(1, a)) == 1 for a in range(1, 256))


def test_rs_corrects_up_to_16_errors_per_codeword_and_fails_beyond():
    rng = np.random.default_rng(4)
    data = rng.integers(0, 256, 892).astype(np.uint8)
    frame = rs.encode_frame(data)
    assert np.array_equal(frame[:892], data)
    out, res = rs.decode_frame(frame)
    assert res == [0, 0, 0, 0] and np.array_equal(out, frame)
    bad = frame.copy()
    for c in range(4):
        pos = rng.choice(255, 16, replace=False) * 4 + c  # interleaved: codeword c = bytes c::4
        bad[pos] ^= rng.integers(1, 256, 16).astype(np.uint8)
    out, res = rs.decode_frame(bad)
    assert res == [16, 16, 16, 16] and np.array_equal(out, frame)
    worse = frame.copy()
    pos = rng.choice(255, 17, replace=False) * 4  # 17 errors in codeword 0
    worse[pos] ^= 0x55
    out, res = rs.decode_frame(worse)
    assert res[0] == -1 and res[1:] == [0, 0, 0]


def test_rs_complemented_codeword_is_still_a_codeword():
    # the all-ones word is a codeword of this code (meteor_decoder notes that a bit-inverted frame still decodes)
    rng = np.random.default_rng(5)
    frame = rs.encode_frame(rng.integers(0, 256, 892).astype(np.uint8))
    out, res = rs.decode_frame(frame ^ 0xFF)
    assert res == [0, 0, 0, 0]


# ---- JPEG-like MCU codec -----------------------------------------------------------------------------------------
def test_huffman_tables_known_codes():
    assert jpeg.AC_CODES[0x00] == (0b1010, 4)  # EOB
    assert jpeg.AC_CODES[0x01] == (0b00, 2)
    assert jpeg.AC_CODES[0xF0] == (0b11111111001, 11)  # ZRL
    assert len(jpeg.AC_CODES) == 162
    assert jpeg.DC_CODES[0] == (0b00, 2) and jpeg.DC_CODES[1] == (0b010, 3) and jpeg.DC_CODES[6] == (0b1110, 4)
    assert jpeg.DC_CODES[11] == (0b111111110, 9)
    # prefix-free
    codes = [format(c, f"0{n}b") for c, n in jpeg.AC_CODES.values()]
    assert not any(a != b and b.startswith(a) for a in codes for b in codes)


def test_quant_table_scaling():
    assert np.array_equal(jpeg.quant_table(50), np.maximum(np.rint(jpeg.STD_QUANT * 1.0), 1).astype(int))  # f = 100
    assert jpeg.quant_table(100).max() == 1  # f = 0 -> all clamped to 1
    q80 = jpeg.quant_table(80)
    assert q80[0] == 6 and q80[63] == 40  # 16 * 0.4, 99 * 0.4
    assert np.array_equal(jpeg.quant_table(30)[:2], np.rint(np.array([16, 11]) * 5000 / 30 / 100))


def test_zigzag_is_a_permutation_and_starts_correctly():
    assert sorted(jpeg.ZIGZAG_POS.tolist()) == list(range(64))
    assert jpeg.ZIGZAG_NAT[:6].tolist() == [0, 1, 8, 16, 9, 2]


def test_dc_only_block_decodes_to_flat_gray():
    # DC coefficient c, quant 16*f: pixel = 128 + c * q0 / 8
    q = 50
    px = np.full((14, 8, 8), 200, dtype=np.uint8)
    data = jpeg.encode_segment(px, q)
    out, err = jpeg.decode_segment(data, q)
    assert not err and out.shape == (14, 8, 8)
    assert np.abs(out.astype(int) - 200).max() <= 2  # one quantisation step of the DC term (16/8 = 2)
    # fewer MCUs than a packet carries: the decoded ones are returned and the shortfall is flagged
    out, err = jpeg.decode_segment(jpeg.encode_segment(px[:3], q), q)
    assert err and 3 <= len(out) < 14  # (zero padding bits of the last byte may decode as an extra MCU)


@pytest.mark.parametrize("q", [30, 50, 70, 90])
def test_mcu_roundtrip_psnr(q):
    rng = np.random.default_rng(q)
    x = np.linspace(20, 230, 112)[None, :].repeat(8, 0)
    blocks = np.stack([x[:, i * 8:i * 8 + 8] for i in range(14)])
    blocks = np.clip(blocks + rng.normal(0, 4, blocks.shape), 0, 255).astype(np.uint8)
    out, err = jpeg.decode_segment(jpeg.encode_segment(blocks, q), q)
    assert not err and out.shape == blocks.shape
    mse = np.mean((out.astype(float) - blocks) ** 2)
    assert 10 * np.log10(255 ** 2 / mse) > (28 if q >= 50 else 24)


def test_idct_matches_reference_dct_and_huffman_error_flag():
    rng = np.random.default_rng(6)
    blk = rng.integers(0, 256, (3, 8, 8)).astype(np.uint8)
    qt = jpeg.quant_table(100)  # all ones: nearly lossless
    zz = np.rint(dctn(blk.astype(float) - 128, axes=(1, 2), norm="ortho").reshape(-1, 64)[:, jpeg.ZIGZAG_NAT]).astype(int)
    out = jpeg.coefficients_to_pixels(zz, 100)
    assert np.abs(out.astype(int) - blk).max() <= 2
    # a stream of 0xFF bytes is not a valid DC code: error flagged, no MCU returned
    _, used, err = jpeg.decode_coefficients(b"\xff" * 20)
    assert err


# ---- packets ------------------------------------------------------------------------------------------------------
def _zone_stream(packets, zone=882):
    stream = b"".join(packets)
    starts, off = [], 0
    for p in packets:
        starts.append(off)
        off += len(p)
    stream += bytes(-len(stream) % zone)
    out = []
    for z in range(len(stream) // zone):
        inside = [s for s in starts if z * zone <= s < (z + 1) * zone]
        out.append((inside[0] - z * zone if inside else 2047, stream[z * zone:(z + 1) * zone]))
    return out


def test_packet_reassembly_across_vcdus_and_gap_handling():
    pk = [framing.build_packet(64 + (i % 3), i, 1000 + i, bytes([i % 251]) * (300 + 40 * i)) for i in range(12)]
    asm = framing.PacketAssembler()
    got = []
    for n, (ptr, zone) in enumerate(_zone_stream(pk)):
        got += asm.feed(framing.parse_vcdu(framing.build_vcdu(n, 0x2E, 5, ptr, zone)))
    assert [(p.apid, p.seq, p.ms) for p in got] == [(64 + (i % 3), i, 1000 + i) for i in range(12)]
    assert got[5].data == bytes([5]) * (300 + 200)
    # a missing VCDU counter: the packet that spanned the gap is dropped, the others survive
    asm = framing.PacketAssembler()
    got = []
    for n, (ptr, zone) in enumerate(_zone_stream(pk)):
        if n == 2:
            continue
        got += asm.feed(framing.parse_vcdu(framing.build_vcdu(n, 0x2E, 5, ptr, zone)))
    assert asm.gaps == 1 and 0 < len(got) < 12
    assert all(p.data == bytes([p.seq % 251]) * (300 + 40 * p.seq) for p in got)
    # fill VCDUs (VCID 63) are ignored
    assert asm.feed(framing.parse_vcdu(framing.build_vcdu(99, 0x2E, 63, 2047, bytes(882)))) == []


# ---- image assembly -----------------------------------------------------------------------------------------------
def _stripe_packets(apid, seq0, stripe_value, q=70):
    out = []
    for j in range(14):
        blk = np.full((14, 8, 8), stripe_value, dtype=np.uint8)
        out.append((apid, seq0 + j, bytes([j * 14, 0, 0, 0, 0, q]) + jpeg.encode_segment(blk, q)))
    return out


def test_image_rows_follow_sequence_numbers_and_missing_packets_leave_gaps():
    a = image.ImageAssembler()
    seq = 0
    for stripe in range(5):
        for apid in (64, 65, 66):
            if stripe == 2 and apid == 65:  # a whole lost stripe of one channel
                seq += 14
                continue
            for ap, s, d in _stripe_packets(apid, seq, 40 + 40 * stripe):
                a.add(ap, s, d)
            seq += 14
        seq += 1  # APID 70 packet
    im = a.images()
    assert a.stride == 43 and a.lines == 5
    assert im[64].shape == (40, 1568) == im[66].shape
    for stripe in range(5):
        for apid in (64, 66):
            assert abs(int(im[apid][stripe * 8 + 4, 100]) - (40 + 40 * stripe)) <= 3
    assert im[65][2 * 8 + 4, 100] == 0 and abs(int(im[65][3 * 8 + 4, 100]) - 160) <= 3


def test_stride_is_learned_from_the_channel_count_and_wrap_handled():
    a = image.ImageAssembler()
    seq = 16384 - 30  # the 14 bit counter wraps during the recording
    for stripe in range(4):
        for apid in (64, 65):  # only two channels: 29 packets per stripe
            for ap, s, d in _stripe_packets(apid, seq & 0x3FFF, 60 + 30 * stripe):
                a.add(ap, s, d)
            seq += 14
        seq += 1
    assert a.stride == 29 and a.lines == 4
    assert abs(int(a.images()[64][3 * 8 + 3, 50]) - 150) <= 3


def test_composite_and_equalise():
    rng = np.random.default_rng(7)
    ch = {a: np.clip(rng.normal(80 + 20 * a % 3, 15, (64, 1568)), 1, 254).astype(np.uint8) for a in (64, 65, 66)}
    rgb = image.composite(ch, 66, 65, 64)
    assert rgb.shape == (64, 1568, 3) and rgb.dtype == np.uint8
    flat = image.equalize(ch[64])
    assert np.percentile(flat, 90) > 200 and np.percentile(flat, 10) < 50  # histogram spread over the full range
    raw = image.composite(ch, 66, 65, 64, equalize_channels=False)
    assert np.array_equal(raw[:, :, 2], ch[64])
    black = image.composite(ch, 66, 65, 69)  # channel never received
    assert not black[:, :, 2].any()
    assert image.composite({}, 1, 2, 3).shape[0] == 0


# ---- front-end building blocks -----------------------------------------------------------------------------------
def test_rrc_taps_unit_energy_and_nyquist_property():
    h = rrc_taps(0.6)
    assert abs(np.sum(h ** 2) - 1) < 1e-9
    g = np.convolve(h, h)
    c = len(g) // 2
    assert abs(g[c + 4 * 3] / g[c]) < 0.02  # zero ISI at symbol spacing (4 samples/symbol) after matched filtering


@pytest.mark.parametrize("fs", [144000, 250000, 1_000_000, 2_400_000])
def test_streaming_resampler_is_chunk_independent(fs):
    rng = np.random.default_rng(8)
    t = np.arange(fs // 4)
    x = (np.exp(2j * np.pi * 9000 * t / fs) + 0.3 * np.exp(-2j * np.pi * 21000 * t / fs)).astype(np.complex64)
    one = StreamResampler(fs, 288000).feed(x)
    r = StreamResampler(fs, 288000)
    parts = []
    i = 0
    while i < len(x):
        n = int(rng.integers(1000, 30000))
        parts.append(r.feed(x[i:i + n]))
        i += n
    chunked = np.concatenate(parts)
    m = min(len(one), len(chunked))
    assert m > 0.9 * len(x) * 288000 / fs - 100 and abs(len(one) - len(chunked)) <= 1
    assert np.max(np.abs(one[:m] - chunked[:m])) < 1e-4
    # a tone at 9 kHz stays at 9 kHz
    spec = np.abs(np.fft.fft(chunked[1000:1000 + 16384] * np.hanning(16384)))
    assert abs(np.fft.fftfreq(16384, 1 / 288000)[int(np.argmax(spec))] - 9000) < 40
