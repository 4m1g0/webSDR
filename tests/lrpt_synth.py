"""Synthetic Meteor-M LRPT transmitter used by the LRPT tests (image -> IQ with impairments).

Chain: image -> 8x8 DCT / Huffman MCU segments -> source packets -> M_PDU/VCDU -> RS(255,223)x4 -> randomise -> ASM ->
conv. encode (K=7, 1/2) [-> differential encode] -> QPSK or OQPSK -> RRC -> resample -> CFO, clock error, noise.

This is an independent *encoder* written against the same specification as the decoder; it proves self-consistency
of the chain, not agreement with a real satellite.
"""
from __future__ import annotations

from fractions import Fraction

import numpy as np
from scipy import signal
from scipy.interpolate import CubicSpline

from websdr.apps.sat.lrpt import conv, rs
from websdr.apps.sat.lrpt.framing import (ASM_BYTES, VCDU_BYTES, PACKET_ZONE_OFFSET, build_packet, build_vcdu,
                                          randomize)
from websdr.apps.sat.lrpt.frontend import rrc_taps
from websdr.apps.sat.lrpt.image import WIDTH
from websdr.apps.sat.lrpt.jpeg import MCU_PER_PACKET, encode_segment

SYMBOL_RATE = 72000.0
ZONE = VCDU_BYTES - PACKET_ZONE_OFFSET  # 882


def test_image(stripes: int, seed: int = 0, kind: int = 0) -> np.ndarray:
    """Smooth synthetic scene (gradients, discs, texture) of ``stripes*8`` rows x 1568 columns, uint8."""
    h = stripes * 8
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:WIDTH].astype(np.float32)
    img = 110 + 60 * np.sin(xx / (150.0 + 40 * kind)) * np.cos(yy / (25.0 + 5 * kind))
    for _ in range(6):
        cx, cy, r = rng.uniform(0, WIDTH), rng.uniform(0, h), rng.uniform(30, 120)
        img += 70 * np.exp(-(((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * r * r)))
    img += rng.normal(0, 3, img.shape)
    return np.clip(img, 8, 247).astype(np.uint8)


def image_packets(images: dict, q: int = 70, start_seq: int = 0, time_ms: int = 0, slots=None):
    """images: {apid: (rows, 1568)} with the same height.  Returns list of packet bytes in transmission order."""
    slots = slots or {a: i for i, a in enumerate(sorted(images))}
    nstr = next(iter(images.values())).shape[0] // 8
    pk = []
    seq = start_seq
    for s in range(nstr):
        for apid in sorted(images, key=lambda a: slots[a]):
            blocks = images[apid][s * 8:(s + 1) * 8].reshape(8, 196, 8).transpose(1, 0, 2)  # (196, 8, 8)
            for j in range(14):
                seg = encode_segment(blocks[j * 14:(j + 1) * 14], q)
                data = bytes([j * 14, 0, 0, 0, 0, q]) + seg
                pk.append(build_packet(apid, seq, time_ms + s * 1000, data))
                seq = (seq + 1) & 0x3FFF
        h, m, sec = 12, 34, (s % 60)
        tdata = bytes(8) + bytes([h, m, sec, 0]) + bytes(2)
        pk.append(build_packet(70, seq, time_ms + s * 1000, tdata))
        seq = (seq + 1) & 0x3FFF
    return pk


def packets_to_cadus(packets, scid: int = 0x2E, vcid: int = 5, counter0: int = 0, tail_frames: int = 3):
    """Pack source packets into M_PDU zones; returns the list of 1024 byte CADUs (ASM + randomised RS blocks)."""
    stream = b"".join(packets)
    # packet start offsets
    starts = []
    off = 0
    for p in packets:
        starts.append(off)
        off += len(p)
    total = len(stream)
    nz = -(-total // ZONE)
    pad_needed = nz * ZONE - total
    if pad_needed:
        if pad_needed >= 20:
            idle = build_packet(2047, 0, 0, bytes(pad_needed - 14))
            stream += idle
        else:
            stream += bytes(pad_needed)
    cadus = []
    sa = np.array(starts)
    for z in range(nz):
        zone = stream[z * ZONE:(z + 1) * ZONE]
        lo, hi = z * ZONE, (z + 1) * ZONE
        inside = sa[(sa >= lo) & (sa < hi)]
        hdr_ptr = int(inside[0] - lo) if len(inside) else 2047
        vcdu = build_vcdu((counter0 + z) & 0xFFFFFF, scid, vcid, hdr_ptr, zone)
        block = rs.encode_frame(np.frombuffer(vcdu, dtype=np.uint8))
        cadus.append(ASM_BYTES + randomize(block).tobytes())
    for z in range(tail_frames):  # fill frames (VCID 63) so that the last real frame is not cut by the stream end
        vcdu = build_vcdu((counter0 + nz + z) & 0xFFFFFF, scid, 63, 2047, bytes(ZONE))
        block = rs.encode_frame(np.frombuffer(vcdu, dtype=np.uint8))
        cadus.append(ASM_BYTES + randomize(block).tobytes())
    return cadus


def cadus_to_symbols(cadus, diff=False):
    """Concatenate CADUs, convolutionally encode, return (I, Q) float arrays of +-1.

    diff: False | 'symbol' (True): differential coding of each rail on the symbols | 'nrzm': NRZ-M on the info bits
    before the convolutional coder (Meteor-M2-3/M2-4 style)."""
    data = np.frombuffer(b"".join(cadus), dtype=np.uint8)
    bits = np.unpackbits(data)
    if diff == "nrzm":
        bits = conv.nrzm_encode(bits)
    coded = conv.encode(bits)
    i = 1.0 - 2.0 * coded[0::2].astype(np.float32)
    q = 1.0 - 2.0 * coded[1::2].astype(np.float32)
    if diff is True or diff == "symbol":
        # receiver: I = sign(d[n] d[n-1]),  Q = -sign(d[n] d[n-1])  ->  d_i = cumprod(i), d_q = cumprod(-q)
        i, q = np.cumprod(i).astype(np.float32), np.cumprod(-q).astype(np.float32)
    return i, q


def modulate(i: np.ndarray, q: np.ndarray, oqpsk: bool, sps: int = 8, beta: float = 0.5) -> np.ndarray:
    n = len(i)
    up = np.zeros(n * sps + sps, dtype=np.complex128)
    up[0:n * sps:sps] += i
    off = sps // 2 if oqpsk else 0
    up[off:n * sps + off:sps][:n] += 1j * q
    h = rrc_taps(beta, sps, 12)
    return signal.fftconvolve(up, h, mode="same") * np.sqrt(sps)


def to_rate(x: np.ndarray, fs_base: float, fs_out: float, ppm: float = 0.0, start_offset: int = 0) -> np.ndarray:
    """Resample from fs_base to fs_out; ppm != 0 uses a cubic spline (clock error of the receiver)."""
    x = x[start_offset:]
    if ppm == 0.0:
        fr = Fraction(int(round(fs_out)), int(round(fs_base)))
        return signal.resample_poly(x, fr.numerator, fr.denominator)
    t_out = np.arange(int(len(x) * fs_out / fs_base * 0.999)) * (fs_base / fs_out) * (1 + ppm * 1e-6)
    cs = CubicSpline(np.arange(len(x)), x)
    return cs(t_out)


def make_iq(images: dict, fs: float, *, oqpsk: bool = False, diff=False, es_n0_db=None, cfo_hz: float = 0.0,
            cfo_drift: float = 0.0, ppm: float = 0.0, start_offset: int = 3, q: int = 70, seed: int = 0,
            phase: float = 0.7, lead_noise_s: float = 0.0, slots=None, rotate90: int = 0, swap_iq: bool = False, beta: float = 0.5):
    """Full transmitter + channel.  Returns (iq complex64, packets)."""
    pk = image_packets(images, q=q, slots=slots)
    cadus = packets_to_cadus(pk)
    i, q_ = cadus_to_symbols(cadus, diff=diff)
    x = modulate(i, q_, oqpsk, beta=beta)
    fs_base = 8 * SYMBOL_RATE
    y = to_rate(x, fs_base, fs, ppm=ppm, start_offset=start_offset)
    n = len(y)
    t = np.arange(n) / fs
    y = y * np.exp(1j * (phase + 2 * np.pi * (cfo_hz * t + 0.5 * cfo_drift * t * t)))
    if rotate90:
        y = y * (1j ** rotate90)
    if swap_iq:
        y = y.imag + 1j * y.real
    rng = np.random.default_rng(seed)
    if es_n0_db is not None:
        p = float(np.mean(np.abs(y) ** 2))
        var = fs * p / (SYMBOL_RATE * 10 ** (es_n0_db / 10))
        noise = (rng.normal(size=n) + 1j * rng.normal(size=n)) * np.sqrt(var / 2)
        y = y + noise
    if lead_noise_s:
        p = float(np.mean(np.abs(y) ** 2))
        k = int(lead_noise_s * fs)
        pre = (rng.normal(size=k) + 1j * rng.normal(size=k)) * np.sqrt(p / 2 * 0.5)
        y = np.concatenate([pre, y])
    return y.astype(np.complex64), pk


def reference_image(img: np.ndarray, q: int = 70) -> np.ndarray:
    """What a perfect receiver must reproduce: the image after the lossy MCU codec (no channel)."""
    from websdr.apps.sat.lrpt.jpeg import decode_segment
    nstr = img.shape[0] // 8
    out = np.zeros_like(img)
    for s in range(nstr):
        blocks = img[s * 8:(s + 1) * 8].reshape(8, 196, 8).transpose(1, 0, 2)
        for j in range(14):
            px, _ = decode_segment(encode_segment(blocks[j * 14:(j + 1) * 14], q), q)
            out[s * 8:(s + 1) * 8, j * 112:(j + 1) * 112] = px.transpose(1, 0, 2).reshape(8, 112)
    return out


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    mse = np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2)
    return 99.0 if mse == 0 else float(10 * np.log10(255.0 ** 2 / mse))
