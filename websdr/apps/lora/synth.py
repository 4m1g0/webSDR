"""LoRa modulator (full PHY encoder) and a deterministic demo traffic generator.

The waveform is computed analytically as a function of time, so a frame can be rendered at any sample rate
(including non integer samples per symbol), with carrier offset, sampling clock offset, and in arbitrary chunks.
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np

from . import lorawan, meshtastic, phy


class LoraFrame:
    """Symbol timeline of one frame: preamble, sync word, 2.25 down-chirps, payload symbols."""

    def __init__(self, symbols, sf: int, bw: float, *, sync_word: int = 0x34, preamble: int = 8) -> None:
        self.sf, self.bw = int(sf), float(bw)
        self.N = 1 << self.sf
        self.Ts = self.N / self.bw
        N = self.N
        kinds, ids, durs = [], [], []
        for _ in range(preamble):
            kinds.append(0); ids.append(0); durs.append(1.0)
        for v in (((sync_word >> 4) & 0xF) << 3, (sync_word & 0xF) << 3):
            kinds.append(0); ids.append(v % N); durs.append(1.0)
        kinds += [1, 1, 1]; ids += [0, 0, 0]; durs += [1.0, 1.0, 0.25]
        for s in symbols:
            kinds.append(0); ids.append(int(s) % N); durs.append(1.0)
        self.kind = np.array(kinds, np.int8)
        self.id = np.array(ids, np.float64)
        d = np.array(durs, np.float64) * self.Ts
        self.start = np.concatenate([[0.0], np.cumsum(d)])[:-1]
        self.duration = float(d.sum())
        self.preamble = preamble
        self.n_header_payload = len(symbols)
        self.payload_start = float(self.start[preamble + 2 + 3]) if len(symbols) else self.duration

    def render(self, t: np.ndarray, cfo: float = 0.0, phase: float = 0.0) -> np.ndarray:
        """Complex baseband (unit amplitude) at times ``t`` (seconds from frame start); zero outside the frame."""
        t = np.asarray(t, np.float64)
        out = np.zeros(t.shape, np.complex64)
        m = (t >= 0) & (t < self.duration)
        if not m.any():
            return out
        tt = t[m]
        j = np.searchsorted(self.start, tt, side="right") - 1
        tau = tt - self.start[j]
        bw, Ts, N = self.bw, self.Ts, self.N
        idj = self.id[j]
        up = self.kind[j] == 0
        idj = np.where(up, idj, 0.0)
        fold = tau >= Ts * (1.0 - idj / N)
        ph = bw / (2 * Ts) * tau * tau + (idj * bw / N - bw / 2) * tau - np.where(fold, bw * tau, 0.0)
        ph = np.where(up, ph, -ph)                               # down-chirp = conjugate of base up-chirp (id 0, no fold)
        ph = ph + cfo * tt + phase / (2 * np.pi)
        out[m] = np.exp(2j * np.pi * ph).astype(np.complex64)
        return out


def modulate(payload, sf, bw, fs, *, cr=1, crc=True, explicit=True, sync_word=0x34, preamble=8, cfo=0.0,
             snr_db=None, ldro=None, sfo_ppm=0.0, fc=None, lead_symbols=0.0, tail_symbols=0.0, phase=0.0, seed=None):
    """Full PHY encoder -> complex64 IQ at ``fs`` (``fs/bw`` need not be an integer).

    ``cr`` 1..4 means 4/5..4/8. ``cfo`` in Hz. ``sfo_ppm``: transmit symbol clock vs receiver sample clock.
    ``fc``: carrier frequency in Hz; if given (and ``sfo_ppm`` is 0) the symbol clock error is tied to the carrier
    offset the way real crystals do (``sfo_ppm = cfo / fc``). ``snr_db``: SNR inside the chirp bandwidth (signal power 1, white noise limited to ~1.1 BW when fs > BW, as a
    real channel filter would leave it). ``lead_symbols``/``tail_symbols``: noise-only padding before/after.
    """
    payload = bytes(payload)
    if fc and not sfo_ppm:
        sfo_ppm = cfo / float(fc) * 1e6
    symbols = phy.encode_symbols(payload, sf, bw, cr, crc, explicit, ldro)
    fr = LoraFrame(symbols, sf, bw, sync_word=sync_word, preamble=preamble)
    return render_frame(fr, fs, cfo=cfo, snr_db=snr_db, sfo_ppm=sfo_ppm, lead_symbols=lead_symbols,
                        tail_symbols=tail_symbols, phase=phase, seed=seed)


def render_frame(fr: LoraFrame, fs, *, cfo=0.0, snr_db=None, sfo_ppm=0.0, lead_symbols=0.0, tail_symbols=0.0,
                 phase=0.0, seed=None) -> np.ndarray:
    lead = lead_symbols * fr.Ts
    total = lead + fr.duration + tail_symbols * fr.Ts
    n = int(math.ceil(total * fs))
    t = np.arange(n) / float(fs) - lead
    x = fr.render(t * (1.0 + sfo_ppm * 1e-6), cfo=cfo, phase=phase)
    if snr_db is not None:
        x = x + noise_like(n, fs, fr.bw, snr_db, seed)
    return x.astype(np.complex64)


def noise_like(n, fs, bw, snr_db, seed=None) -> np.ndarray:
    """Complex noise for a unit-power signal of bandwidth ``bw`` sampled at ``fs`` (SNR measured in ``bw``)."""
    rng = np.random.default_rng(seed)
    os_ = fs / float(bw)
    var = os_ / (10 ** (snr_db / 10.0))                           # total variance per sample at fs
    z = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * math.sqrt(var / 2)
    if os_ > 1.3:                                                # emulate the channel filter: keep +-0.55 BW
        Z = np.fft.fft(z)
        f = np.fft.fftfreq(n, 1.0 / fs)
        Z[np.abs(f) > 0.55 * bw] = 0
        z = np.fft.ifft(Z)                                       # PSD unchanged: SNR in BW as requested
    return z.astype(np.complex64)


# ================================================================================================ demo traffic
class _Chan:
    def __init__(self, freq, sf, bw, period, jitter, kind, amp, plen, sync=0x34, preamble=8):
        self.freq, self.sf, self.bw, self.period, self.jitter, self.kind, self.amp, self.plen = (
            freq, sf, bw, period, jitter, kind, amp, plen)
        self.sync, self.preamble = sync, preamble


# Public DEMO keys (they protect nothing): load them in the Debug panel to see MIC OK and decrypted payloads.
DEMO_DEVADDR = 0x26011BEF
DEMO_NWKSKEY = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
DEMO_APPSKEY = bytes.fromhex("101112131415161718191a1b1c1d1e1f")
DEMO_MESH_NODES = [(0x0A1B2C3D, "Demo Alpha", "ALPH"), (0x0A1B2C3E, "Demo Bravo", "BRVO"), (0x0A1B2C3F, "Demo Charlie", "CHRL")]


def demo_lorawan_uplink(k: int, rng) -> bytes:
    """Unconfirmed uplink with a valid MIC and an encrypted payload under the demo keys (FCnt = k)."""
    fcnt = k & 0xFFFF
    body = ("T=%d.%dC n=%d" % (20 + int(rng.integers(0, 5)), int(rng.integers(0, 10)), k)).encode()
    frm = lorawan.decrypt_frm_payload(DEMO_APPSKEY, body, DEMO_DEVADDR, fcnt, True)
    fopts = bytes([0x06, 0xFF, 0x1E]) if k % 5 == 4 else b""        # DevStatusAns: battery unknown, margin 30
    msg = (bytes([0x40]) + DEMO_DEVADDR.to_bytes(4, "little") + bytes([0x80 | len(fopts)]) + fcnt.to_bytes(2, "little") +
           fopts + bytes([2]) + frm)
    return msg + lorawan.data_mic_10(DEMO_NWKSKEY, msg + bytes(4), DEMO_DEVADDR, fcnt, True)


def demo_meshtastic(k: int, rng) -> bytes:
    """Meshtastic LongFast frame (default key): rotates through text, node info, position and telemetry."""
    nid, long_name, short = DEMO_MESH_NODES[k % 3]
    kind = (k // 3) % 4
    pb = meshtastic.pb
    if kind == 0:
        data = pb(1, "varint", 1) + pb(2, "bytes", ("Hello mesh #%d from %s" % (k, short)).encode())
    elif kind == 1:
        user = pb(1, "str", "!%08x" % nid) + pb(2, "str", long_name) + pb(3, "str", short) + pb(5, "varint", 43)
        data = pb(1, "varint", 4) + pb(2, "bytes", user) + pb(3, "bool", 1)
    elif kind == 2:
        pos = pb(1, "sfixed32", int((40.4168 + 0.001 * (k % 7)) * 1e7)) + pb(2, "sfixed32", int(-3.7038 * 1e7)) + pb(3, "varint", 650)
        data = pb(1, "varint", 3) + pb(2, "bytes", pos)
    else:
        dev = pb(1, "varint", 87 - k % 9) + pb(2, "float", 4.05) + pb(3, "float", 3.2) + pb(4, "float", 0.4) + pb(5, "varint", 3600 + k)
        data = pb(1, "varint", 67) + pb(2, "bytes", pb(2, "bytes", dev))
    hops = int(rng.integers(0, 3))
    return meshtastic.build_packet(0xFFFFFFFF, nid, 0x1000 + k, data, meshtastic.DEFAULT_PSK,
                                   meshtastic.channel_hash("LongFast", meshtastic.DEFAULT_PSK), hop_limit=3 - hops, hop_start=3)


_TEXTS = ["Hello LoRa #{k}", "Demo node #{k} T=21.{d}C", "ping {k}", "sensor-A1 v=3.{d}V n={k}",
          "WebSDR LoRa test frame {k} / {d}"]


class LoraDemo:
    """Deterministic synthetic LoRa traffic; ``render(center, fs, idx)`` is a pure function of the sample index."""

    def __init__(self, seed: int = 20260101, channels=None) -> None:
        self.seed = int(seed)
        self.channels = channels or [
            _Chan(868.1e6, 7, 125000, 1.5, 0.5, "lorawan", 0.06, 14),
            _Chan(868.3e6, 9, 125000, 2.7, 0.8, "text", 0.05, 22),
            _Chan(868.5e6, 12, 125000, 9.0, 2.0, "text", 0.04, 36),
            _Chan(867.5e6, 7, 125000, 2.3, 0.6, "lorawan_keyed", 0.05, 0),
            _Chan(869.525e6, 11, 250000, 6.0, 1.0, "meshtastic", 0.05, 0, sync=0x2B, preamble=16),
            _Chan(867.7e6, 10, 125000, 4.0, 0.8, "text", 0.0009, 20),           # some 10 dB below the noise: only correlation finds it
        ]
        self._cache: dict = {}

    def packet(self, ci: int, k: int):
        """(start_time_s, LoraFrame, cfo_hz, amplitude, payload bytes) for packet ``k`` of channel ``ci``."""
        key = (ci, k)
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        ch = self.channels[ci]
        rng = np.random.default_rng([self.seed, ci, k & 0xFFFFFFFF])
        t0 = k * ch.period + ch.period * 0.3 + (rng.random() - 0.5) * ch.jitter
        cfo = float(rng.uniform(-3000, 3000))
        amp = ch.amp * float(rng.uniform(0.6, 1.2))
        if ch.kind == "lorawan":
            fport = int(rng.integers(1, 5))
            body = bytes(rng.integers(0, 256, ch.plen - 13 if ch.plen > 13 else 1, dtype=np.uint8))
            pl = (bytes([0x40]) + int(0x26011BDA + ci).to_bytes(4, "little") + bytes([0x00]) +
                  (k & 0xFFFF).to_bytes(2, "little") + bytes([fport]) + body +
                  bytes(rng.integers(0, 256, 4, dtype=np.uint8)))
        elif ch.kind == "lorawan_keyed":
            pl = demo_lorawan_uplink(k, rng)
        elif ch.kind == "meshtastic":
            pl = demo_meshtastic(k, rng)
        else:
            txt = _TEXTS[int(rng.integers(0, len(_TEXTS)))].format(k=k, d=int(rng.integers(0, 10)))
            pl = (txt + " " * ch.plen)[:ch.plen].encode()
        syms = phy.encode_symbols(pl, ch.sf, ch.bw, 1, True, True, None)
        fr = LoraFrame(syms, ch.sf, ch.bw, sync_word=ch.sync, preamble=ch.preamble)
        res = (t0, fr, cfo, amp, pl)
        if len(self._cache) > 64:
            self._cache.clear()
        self._cache[key] = res
        return res

    def render(self, center_hz, sample_rate, idx):
        fs = float(sample_rate)
        idx = np.asarray(idx)
        t_a, t_b = idx[0] / fs, (idx[-1] + 1) / fs
        out = None
        for ci, ch in enumerate(self.channels):
            off = ch.freq - center_hz
            if abs(off) + ch.bw * 0.6 > fs / 2:
                continue
            dur_max = 110 * (2 ** ch.sf) / ch.bw
            k0 = int(math.floor((t_a - dur_max) / ch.period)) - 1
            k1 = int(math.floor(t_b / ch.period)) + 1
            for k in range(max(k0, 0), k1 + 1):
                t0, fr, cfo, amp, _ = self.packet(ci, k)
                if t0 >= t_b or t0 + fr.duration <= t_a:
                    continue
                t = idx / fs - t0
                y = fr.render(t, cfo=cfo + off) * np.float32(amp)
                if out is None:
                    out = np.zeros(len(idx), np.complex64)
                out += y
        return out

    __call__ = render
