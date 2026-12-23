"""Exports of the FM rewind buffer: raw wideband IQ, channel IQ and demodulated audio.

All of them work on a sample range ``[s0, s1)`` of a ``Recording`` (``ring.py``) and never touch hardware:

* ``raw``      -- the cu8 bytes of the ring (rtl_sdr format) + a ``.json`` sidecar, in one ``.zip``.
* ``channel``  -- the tuned channel only: frequency shifted to 0, low-pass filtered, decimated to 48 / 240 / 480 kS/s.
                  ``cf32`` (complex float32) or ``cs16`` (int16, scaled to 90 % of full scale, the gain is in the sidecar),
                  each with a sidecar in a ``.zip``; or ``wav``: 2-channel 16 bit WAV (I = left, Q = right) named like SDR#
                  recordings (``SDRSharp_<date>_<time>Z_<Hz>Hz_IQ.wav``) so SDR programs pick up the frequency from the name.
* ``audio``    -- what you would hear (same ``Demodulator`` as the live path), 16 bit WAV, 48 kHz.

Results are written to an anonymous temporary file in chunks, so memory stays bounded; one export may not exceed
``max_bytes`` (default 1 GiB, ``WEBSDR_FM_EXPORT_MAX_MB``) and the error says how long a selection could be.
"""
from __future__ import annotations

import json
import math
import os
import struct
import tempfile
import time
import zipfile
from dataclasses import dataclass
from fractions import Fraction

import numpy as np

from .dsp import AUDIO_RATE, DEFAULT_BANDWIDTH, MODES, SSB_MODES, Demodulator, Resampler, lowpass_taps

MAX_EXPORT_BYTES = int(float(os.environ.get("WEBSDR_FM_EXPORT_MAX_MB", "1024")) * 1024 * 1024)
CHUNK_S = 0.25
CHANNEL_RATES = (48000, 240000, 480000)
KINDS = ("raw", "channel", "audio")
FORMATS = {"raw": ("cu8",), "channel": ("cf32", "cs16", "wav"), "audio": ("wav",)}


class ExportError(ValueError):
    pass


@dataclass
class Export:
    file: object            # open binary file positioned at 0 (anonymous temporary file)
    name: str
    mime: str
    size: int


# ------------------------------------------------------------------------------------------------------------- WAV
def wav_header(n_frames: int, channels: int, rate: int = AUDIO_RATE) -> bytes:
    n = n_frames * channels * 2
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", (36 + n) & 0xFFFFFFFF, b"WAVE", b"fmt ", 16, 1, channels, rate,
                       rate * channels * 2, channels * 2, 16, b"data", n & 0xFFFFFFFF)


def wav_bytes(audio: np.ndarray, rate: int = AUDIO_RATE) -> bytes:
    """16 bit PCM WAV (mono or stereo) of float audio in [-1, 1]."""
    a = np.asarray(audio, dtype=np.float32)
    ch = 1 if a.ndim == 1 else a.shape[1]
    pcm = np.clip(a * 32767.0, -32768, 32767).astype("<i2").tobytes()
    return wav_header(len(a), ch, rate) + pcm


# ------------------------------------------------------------------------------------------------------- channel DSP
class ChannelExtractor:
    """Complex IQ at ``fs`` -> the channel at ``offset_hz`` as complex IQ at ``out_rate`` (stateful, chunk size free)."""

    def __init__(self, fs: float, offset_hz: float, half_hz: float, out_rate: int) -> None:
        self.fs, self.offset, self.out_rate = float(fs), float(offset_hz), int(out_rate)
        self.m1 = max(1, int(self.fs // (2 * self.out_rate)))
        fs1 = self.fs / self.m1
        self._dec = Resampler(lowpass_taps(self.fs, half_hz, max(fs1 - half_hz, half_hz * 1.2)), 1, self.m1) if self.m1 > 1 else None
        frac = Fraction(self.out_rate * self.m1, int(round(self.fs)))
        up, down = frac.numerator, frac.denominator
        self._rs = Resampler(lowpass_taps(fs1 * up, min(half_hz, 0.42 * self.out_rate), 0.5 * self.out_rate), up, down)
        self._phase = 0.0

    def process(self, iq: np.ndarray) -> np.ndarray:
        x = np.asarray(iq, dtype=np.complex64)
        n = len(x)
        if self.offset:
            w = -2.0 * math.pi * self.offset / self.fs
            x = x * np.exp(1j * (self._phase + w * np.arange(n))).astype(np.complex64)
            self._phase = (self._phase + w * n) % (2.0 * math.pi)
        if self._dec is not None:
            x = self._dec.process(x)
        return self._rs.process(x)


def channel_params(rec, freq_hz: float, mode: str, bw: float | None) -> tuple[float, float, int, float]:
    """(offset from the centre, half bandwidth of the channel filter, output rate, bandwidth)."""
    if mode not in MODES:
        raise ExportError(f"mode must be one of {MODES}")
    bw = float(bw or DEFAULT_BANDWIDTH[mode])
    if not 500.0 <= bw <= 400000.0:
        raise ExportError("bandwidth out of range")
    half = (bw * 1.1 + 400.0) if mode in SSB_MODES else bw / 2.0
    off = float(freq_hz) - float(rec.center_hz)
    if abs(off) + half > rec.fs / 2 * 0.98:
        raise ExportError("the channel is not inside the recorded span")
    for r in CHANNEL_RATES:
        if 0.42 * r >= half:
            return off, half, r, bw
    raise ExportError("bandwidth too wide for a channel export")


# ---------------------------------------------------------------------------------------------------------- planning
def _clip(rec, s0: int, s1: int) -> tuple[int, int]:
    s0, s1 = max(int(s0), rec.ring.oldest), min(int(s1), rec.ring.total)
    if s1 - s0 < 1024:
        raise ExportError("nothing recorded in that time window (it may have been overwritten)")
    return s0, s1


def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + "Z"


def plan(rec, kind: str, fmt: str | None, s0: int, s1: int, freq_hz: float | None = None, mode: str = "nfm",
         bw: float | None = None, max_bytes: int | None = None) -> dict:
    """Validate an export and return ``{"bytes", "name", "mime", "s0", "s1", "duration_s", "rate"}`` without doing the work.
    Raises ``ExportError`` (clear message) for a bad request, an empty window or an export above the size cap."""
    max_bytes = MAX_EXPORT_BYTES if max_bytes is None else max_bytes
    if kind not in KINDS:
        raise ExportError(f"kind must be one of {KINDS}")
    fmt = fmt or FORMATS[kind][0]
    if fmt not in FORMATS[kind]:
        raise ExportError(f"format for {kind} must be one of {FORMATS[kind]}")
    s0, s1 = _clip(rec, s0, s1)
    n, dur = s1 - s0, (s1 - s0) / rec.fs
    t0 = rec.index.time_of(s0)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(t0))
    freq_hz = rec.center_hz if freq_hz is None else float(freq_hz)
    if kind == "raw":
        size, rate = n * 2, rec.fs
        name = f"fm_{stamp}_{rec.center_hz / 1e6:.4f}MHz_{rec.fs // 1000}k_cu8.zip"
        mime, per_s = "application/zip", rec.fs * 2
    else:
        off, half, rate, bw = channel_params(rec, freq_hz, mode, bw)
        if kind == "channel":
            n_out = int(dur * rate)
            if fmt == "wav":
                size, per_s = 44 + n_out * 4, rate * 4
                name = f"SDRSharp_{time.strftime('%Y%m%d_%H%M%S', time.gmtime(t0))}Z_{int(round(freq_hz))}Hz_IQ.wav"
                mime = "audio/wav"
            else:
                size, per_s = n_out * (8 if fmt == "cf32" else 4) + 1024, rate * (8 if fmt == "cf32" else 4)
                name = f"fm_{stamp}_{freq_hz / 1e6:.4f}MHz_{mode}_{rate // 1000}k_{fmt}.zip"
                mime = "application/zip"
        else:
            ch = 2 if mode == "wfm" else 1
            n_out = int(dur * AUDIO_RATE)
            size, per_s, rate = 44 + n_out * 2 * ch, AUDIO_RATE * 2 * ch, AUDIO_RATE
            name = f"fm_{stamp}_{freq_hz / 1e6:.4f}MHz_{mode}.wav"
            mime = "audio/wav"
    if size > max_bytes:
        raise ExportError(f"the selection is too large: {size / 1e6:.0f} MB (limit {max_bytes / 1e6:.0f} MB). "
                          f"Select at most {max_bytes / per_s:.0f} s for this export type.")
    return {"bytes": int(size), "name": name, "mime": mime, "s0": s0, "s1": s1, "duration_s": dur, "rate": rate,
            "start_time": t0, "kind": kind, "format": fmt}


def sidecar(rec, kind: str, fmt: str, s0: int, s1: int, **extra) -> dict:
    t0 = rec.index.time_of(s0)
    out = {"generator": "websdr fm rewind", "kind": kind, "format": fmt, "start_sample": int(s0), "n_input_samples": int(s1 - s0),
           "duration_s": (s1 - s0) / rec.fs, "start_time": t0, "start_time_iso": _iso(t0),
           "wideband_center_hz": rec.center_hz, "wideband_sample_rate": rec.fs, "gaps": rec.index.gaps_between(s0, s1)}
    out.update(extra)
    return out


# ------------------------------------------------------------------------------------------------------------ builders
def _tmp() -> object:
    return tempfile.TemporaryFile(prefix="websdr-fm-export-")


def _finish(f, name: str, mime: str) -> Export:
    size = f.seek(0, os.SEEK_END)
    f.seek(0)
    return Export(f, name, mime, size)


def build(rec, kind: str, fmt: str | None, s0: int, s1: int, freq_hz: float | None = None, mode: str = "nfm",
          bw: float | None = None, squelch_db: float | None = None, deemph_us: float = 50.0, normalize: bool = True,
          max_bytes: int | None = None) -> Export:
    """Do the export (blocking: call it from an executor).  See ``plan`` for the errors."""
    p = plan(rec, kind, fmt, s0, s1, freq_hz, mode, bw, max_bytes)
    fmt, s0, s1 = p["format"], p["s0"], p["s1"]
    freq_hz = rec.center_hz if freq_hz is None else float(freq_hz)
    chunk = max(4096, int(rec.fs * CHUNK_S))
    if kind == "raw":
        return _build_raw(rec, p, s0, s1, chunk, freq_hz)
    off, half, rate, bw = channel_params(rec, freq_hz, mode, bw)
    if kind == "channel":
        return _build_channel(rec, p, fmt, s0, s1, chunk, freq_hz, mode, bw, off, half, rate)
    return _build_audio(rec, p, s0, s1, chunk, freq_hz, mode, bw, off, squelch_db, deemph_us, normalize)


def _stream_raw(rec, s0: int, s1: int, chunk: int, sink) -> int:
    """Copy the cu8 bytes of [s0, s1) to ``sink.write``; stops at the first sample that was overwritten.  Returns samples written."""
    pos = s0
    while pos < s1:
        first, u8 = rec.ring.read(pos, min(chunk, s1 - pos))
        if first != pos or not len(u8):
            break
        sink.write(u8.tobytes())
        pos += len(u8) // 2
    return pos - s0


def _build_raw(rec, p, s0, s1, chunk, freq_hz) -> Export:
    f = _tmp()
    base = p["name"][:-4]
    with zipfile.ZipFile(f, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
        with zf.open(base.replace("_cu8", "") + ".cu8", "w", force_zip64=True) as w:
            done = _stream_raw(rec, s0, s1, chunk, w)
        meta = sidecar(rec, "raw", "cu8", s0, s0 + done, center_hz=rec.center_hz, sample_rate=rec.fs, n_samples=done,
                       selection_freq_hz=freq_hz,
                       note="Interleaved unsigned 8 bit I/Q (rtl_sdr format): complex = (byte - 127.5) / 127.5. Open with "
                            "`rtl_433 -r file.cu8 -s <sample_rate> -f <center_hz>`, inspectrum, GNU Radio or SDR++.")
        zf.writestr(base.replace("_cu8", "") + ".cu8.json", json.dumps(meta, indent=2))
    return _finish(f, p["name"], p["mime"])


def _build_channel(rec, p, fmt, s0, s1, chunk, freq_hz, mode, bw, off, half, rate) -> Export:
    ex = ChannelExtractor(rec.fs, off, half, rate)
    tmp, peak, n_out = _tmp(), 0.0, 0
    for _first, iq in rec.iter_iq(s0, s1, chunk):
        y = ex.process(iq)
        if len(y):
            peak = max(peak, float(np.abs(y).max()))
            buf = np.empty(2 * len(y), dtype="<f4")
            buf[0::2], buf[1::2] = y.real, y.imag
            tmp.write(buf.tobytes())
            n_out += len(y)
    if n_out == 0:
        tmp.close()
        raise ExportError("nothing recorded in that time window (it may have been overwritten)")
    gain = 0.9 / peak if peak > 1e-9 else 1.0
    out = _tmp()
    stem = p["name"][:-4]
    common = dict(center_hz=freq_hz, sample_rate=rate, n_samples=n_out, selection_mode=mode, selection_bandwidth_hz=bw,
                  channel_filter_half_width_hz=half)
    if mode in SSB_MODES:
        common["note_sideband"] = "centre = dial frequency (suppressed carrier); the wanted sideband is " + ("above" if mode == "usb" else "below") + " it"
    tmp.seek(0)
    if fmt == "wav":
        out.write(wav_header(n_out, 2, rate))
        _convert(tmp, out, gain)
        return _finish(out, p["name"], p["mime"])
    ext = "cf32" if fmt == "cf32" else "cs16"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
        with zf.open(f"{stem.rsplit('_', 1)[0]}.{ext}", "w", force_zip64=True) as w:
            if fmt == "cf32":
                while True:
                    b = tmp.read(1 << 20)
                    if not b:
                        break
                    w.write(b)
            else:
                _convert(tmp, w, gain)
        extra = dict(common, scale_applied=gain if fmt == "cs16" else 1.0)
        extra["note"] = ("Interleaved little-endian " + ("float32" if fmt == "cf32" else "int16, full scale 32767 = 1.0 after multiplying by "
                         "scale_applied") + " I/Q at sample_rate, centred on center_hz. Open as raw IQ in SDR++, GNU Radio, inspectrum, "
                         "Universal Radio Hacker.")
        zf.writestr(f"{stem.rsplit('_', 1)[0]}.{ext}.json", json.dumps(sidecar(rec, "channel", fmt, s0, s1, **extra), indent=2))
    tmp.close()
    return _finish(out, p["name"], p["mime"])


def _convert(src, dst, gain: float) -> None:
    """float32 interleaved -> little-endian int16 scaled by ``gain`` (src is closed afterwards)."""
    while True:
        b = src.read(1 << 20)
        if not b:
            break
        a = np.frombuffer(b[: len(b) // 4 * 4], dtype="<f4")
        dst.write(np.clip(np.rint(a * (gain * 32767.0)), -32768, 32767).astype("<i2").tobytes())
    src.close()


def _build_audio(rec, p, s0, s1, chunk, freq_hz, mode, bw, off, squelch_db, deemph_us, normalize) -> Export:
    d = Demodulator(rec.fs, mode, off, bw, squelch_db=squelch_db, deemph_us=deemph_us)
    d.set_rds(False)
    tmp, peak, n_out, ch = _tmp(), 0.0, 0, 1
    for _first, iq in rec.iter_iq(s0, s1, chunk):
        out = d.process(iq)
        if len(out):
            ch = 1 if out.ndim == 1 else out.shape[1]
            peak = max(peak, float(np.abs(out).max()))
            tmp.write(np.ascontiguousarray(out, dtype="<f4").tobytes())
            n_out += len(out)
    if n_out == 0:
        tmp.close()
        raise ExportError("nothing recorded in that time window (it may have been overwritten)")
    gain = (0.8 / peak if peak > 1e-6 else 1.0) if normalize else 1.0
    f = _tmp()
    f.write(wav_header(n_out, ch, AUDIO_RATE))
    tmp.seek(0)
    _convert(tmp, f, gain)
    return _finish(f, p["name"], p["mime"])
