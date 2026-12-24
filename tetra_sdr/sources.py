"""IQ sources: a live RTL-SDR (through the rtl_sdr command line tool) or a recorded file."""
from __future__ import annotations

import shutil
import subprocess
import wave
from pathlib import Path
from typing import Iterator

import numpy as np

DEFAULT_RATE = 1_800_000
DEFAULT_OFFSET = 250_000  # tune this far below the channel so the RTL DC spike does not hit the signal
LOWER_RATES = {288_000: 75_000, 1_008_000: DEFAULT_OFFSET}      # other rates (multiples of 72 kHz) that a small computer may use, and their offset
BLOCK = 262_144           # complex samples per block (multiple of 25 and 72000/1800000 ratios)


def u8_to_complex(raw: np.ndarray) -> np.ndarray:
    x = np.ascontiguousarray(raw).astype(np.float32)
    x -= 127.5
    x /= 128.0
    return x.view(np.complex64)


class RtlSdrSource:
    """Streams IQ from `rtl_sdr` (package `rtl-sdr`)."""

    def __init__(self, freq_hz: float, rate: int = DEFAULT_RATE, gain: float | None = None, ppm: int = 0,
                 offset_hz: float = DEFAULT_OFFSET, device: int = 0):
        exe = shutil.which("rtl_sdr")
        if not exe:
            raise RuntimeError("rtl_sdr not found. Install the rtl-sdr package (e.g. `sudo dnf install rtl-sdr`).")
        self.rate = rate
        self.offset_hz = offset_hz
        self.center = freq_hz - offset_hz
        cmd = [exe, "-d", str(device), "-f", str(int(self.center)), "-s", str(rate), "-p", str(ppm)]
        if gain is not None:
            cmd += ["-g", str(gain)]
        cmd += ["-"]
        self._p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def blocks(self) -> Iterator[np.ndarray]:
        nbytes = min(BLOCK, int(BLOCK * self.rate / DEFAULT_RATE)) * 2
        while True:
            raw = self._p.stdout.read(nbytes)
            if not raw:
                err = self._p.stderr.read().decode(errors="replace").strip()
                raise RuntimeError(f"rtl_sdr stopped: {err or 'no data'}")
            if len(raw) < nbytes:
                raw += self._p.stdout.read(nbytes - len(raw))
            yield u8_to_complex(np.frombuffer(raw[: len(raw) // 2 * 2], dtype=np.uint8))

    def capture(self, seconds: float) -> np.ndarray:
        got, need = [], int(seconds * self.rate)
        for blk in self.blocks():
            got.append(blk)
            if sum(len(g) for g in got) >= need:
                break
        return np.concatenate(got)[:need]

    def close(self):
        if self._p.poll() is None:
            self._p.terminate()
            try:
                self._p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._p.kill()


class DeviceSource:
    """Same interface as ``RtlSdrSource`` on top of any object with ``open(center, rate, gain, ppm)``, ``read(n)`` and ``close()``
    (the pooled HackRF / ADALM-Pluto devices of the websdr shell)."""

    def __init__(self, device, freq_hz: float, rate: int = DEFAULT_RATE, gain: float | None = None, ppm: int = 0,
                 offset_hz: float = DEFAULT_OFFSET):
        self.rate, self.offset_hz, self._dev = int(rate), float(offset_hz), device
        self.center = freq_hz - offset_hz
        self._block = min(BLOCK, int(BLOCK * self.rate / DEFAULT_RATE))     # not more seconds than at the usual rate
        device.open(self.center, self.rate, gain, ppm)

    def blocks(self) -> Iterator[np.ndarray]:
        while True:
            yield self._dev.read(self._block)

    def close(self):
        self._dev.close()


def read_file(path: str, rate: int | None, fmt: str | None = None) -> tuple[np.ndarray, int]:
    """Whole recording as complex64 plus its sample rate.

    Formats: .wav (2-channel PCM16/PCM8/float32, SDR#/SDR++ style), .cu8 (rtl_sdr), .cs8, .cs16, .cf32/.cfile.
    """
    p = Path(path)
    ext = (fmt or p.suffix.lstrip(".")).lower()
    if ext == "wav":
        with wave.open(str(p), "rb") as w:
            ch, width, fs = w.getnchannels(), w.getsampwidth(), w.getframerate()
            data = w.readframes(w.getnframes())
        if ch != 2:
            raise ValueError("WAV must be a 2-channel (I/Q) recording")
        a = np.frombuffer(data, dtype={1: np.uint8, 2: np.int16, 4: np.float32}[width]).astype(np.float32)
        if width == 1:
            a = (a - 127.5) / 128
        elif width == 2:
            a /= 32768
        return (a[0::2] + 1j * a[1::2]).astype(np.complex64), rate or fs
    if rate is None:
        raise ValueError(f"--rate is required for raw .{ext} files")
    if ext in ("cu8", "u8", "iq"):
        return u8_to_complex(np.fromfile(p, dtype=np.uint8)), rate
    if ext in ("cs8", "s8"):
        a = np.fromfile(p, dtype=np.int8).astype(np.float32) / 128
        return (a[0::2] + 1j * a[1::2]).astype(np.complex64), rate
    if ext in ("cs16", "s16"):
        a = np.fromfile(p, dtype=np.int16).astype(np.float32) / 32768
        return (a[0::2] + 1j * a[1::2]).astype(np.complex64), rate
    if ext in ("cf32", "cfile", "fc32"):
        return np.fromfile(p, dtype=np.complex64), rate
    raise ValueError(f"unknown IQ format '{ext}' (use --format cu8|cs8|cs16|cf32|wav)")
