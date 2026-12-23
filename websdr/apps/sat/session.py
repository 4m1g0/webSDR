"""One reception session: reader thread + Doppler tracking (software NCO and, in steps, hardware retune) + decoder.

The receiver is tuned ``OFFSET_FRACTION * fs`` below the target so the carrier never sits on the dongle's DC spike.  The
decoder's NCO follows the Doppler-corrected target continuously; the hardware is retuned only when the target has moved by
``RETUNE_STEP_HZ`` from where it was last tuned.  Data that was acquired before a retune is still in flight for
``retune_latency_samples`` (rtl_tcp), so the NCO keeps using the *old* centre until that many samples have passed.
"""
from __future__ import annotations

import logging
import math
import threading
import time
import wave
from pathlib import Path
from typing import Callable

import numpy as np

from ...device import TuningRefused
from ..fm.dsp import Resampler, lowpass_taps
from . import decoders
from .orbit import Observer, Satellite, doppler_hz

log = logging.getLogger("websdr.sat")

OFFSET_FRACTION = 0.2
RETUNE_STEP_HZ = 2000.0
BLOCKS_PER_SEC = 20
IQ_REC_RATE = 192000.0


class WavWriter:
    """Mono int16 WAV at 48 kHz."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.w = wave.open(str(path), "wb")
        self.w.setnchannels(1)
        self.w.setsampwidth(2)
        self.w.setframerate(48000)
        self.frames = 0

    def write(self, x: np.ndarray) -> None:
        pcm = np.clip(np.asarray(x, np.float32) * 32767.0, -32768, 32767).astype("<i2")
        self.w.writeframes(pcm.tobytes())
        self.frames += len(pcm)

    def close(self) -> None:
        try:
            self.w.close()
        except Exception:
            pass


class IqWriter:
    """Complex int16 baseband (``.cs16``, interleaved I/Q) of the tracked carrier at ~192 kHz."""

    def __init__(self, path: Path, fs: float) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.m = max(1, int(fs // IQ_REC_RATE))
        self.rate = fs / self.m
        self.rs = Resampler(lowpass_taps(fs, 85000.0, max(self.rate - 85000.0, 90000.0), atten=50.0), 1, self.m)
        self.f = open(path, "wb")
        self.phase = 0.0
        self.fs = fs

    def write(self, iq: np.ndarray, offset_hz: float) -> None:
        n = len(iq)
        w = -2.0 * math.pi * offset_hz / self.fs
        y = self.rs.process(np.asarray(iq, np.complex64) * np.exp(1j * (self.phase + w * np.arange(n))).astype(np.complex64))
        self.phase = (self.phase + w * n) % (2 * math.pi)
        out = np.empty(2 * len(y), "<i2")
        out[0::2] = np.clip(y.real * 16000.0, -32768, 32767)
        out[1::2] = np.clip(y.imag * 16000.0, -32768, 32767)
        self.f.write(out.tobytes())

    def close(self) -> None:
        try:
            self.f.close()
        except Exception:
            pass


class Session:
    """Runs on its own thread until ``stop()``.  ``emit(events)`` and ``on_end(error)`` are called from that thread."""

    def __init__(self, dev, decoder_name: str, freq_hz: float, fs: int, clock, emit: Callable, on_end: Callable,
                 sat: Satellite | None = None, observer: Observer | None = None, decoder_opts: dict | None = None,
                 wav: WavWriter | None = None, iqw: IqWriter | None = None, label: str = "") -> None:
        self.dev, self.fs, self.freq_hz, self.clock = dev, int(fs), float(freq_hz), clock
        self.sat, self.observer = sat, observer
        self.emit, self.on_end = emit, on_end
        self.decoder_name = decoder_name
        self.wav, self.iqw, self.label = wav, iqw, label
        self.off0 = OFFSET_FRACTION * self.fs
        self.latency = int(getattr(dev, "retune_latency_samples", 0) or 0)
        self.decoder = decoders.create(decoder_name, self.fs, self.off0, **(decoder_opts or {}))
        self.stop_evt = threading.Event()
        self.thread = threading.Thread(target=self._run, name="sat-session", daemon=True)
        self.hw_center = dev.center_hz
        self.eff_center = dev.center_hz
        self.pending: tuple[int, float] | None = None
        self.n = 0
        self.retunes = 0
        self.stats: dict = {"level_db": -130.0, "doppler_hz": 0.0, "target_hz": self.freq_hz, "az": None, "el": None,
                            "range_km": None, "status": ""}
        self.started = time.time()

    # --------------------------------------------------------------------------------------- geometry
    def target(self, t: float) -> float:
        """Doppler-corrected frequency the carrier currently has at the receiver."""
        if self.sat is None or self.observer is None:
            self.stats.update(doppler_hz=0.0, target_hz=self.freq_hz)
            return self.freq_hz
        az, el, rng, rr = self.sat.look(self.observer, t)
        f = doppler_hz(self.freq_hz, rr)
        self.stats.update(doppler_hz=f - self.freq_hz, target_hz=f, az=az, el=el, range_km=rng)
        return f

    @staticmethod
    def initial_center(freq_hz: float, fs: int) -> float:
        return freq_hz - OFFSET_FRACTION * fs

    def start(self) -> None:
        self.thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self.stop_evt.set()
        if self.thread.is_alive():
            self.thread.join(timeout)

    # --------------------------------------------------------------------------------------- thread
    def _feed(self, seg: np.ndarray, centre: float, target: float) -> None:
        if len(seg) == 0:
            return
        off = target - centre
        self.decoder.set_offset(off)
        ev = self.decoder.feed(seg)
        if self.wav is not None and self.decoder.last_audio is not None and len(self.decoder.last_audio):
            self.wav.write(self.decoder.last_audio)
        if self.iqw is not None:
            self.iqw.write(seg, off)
        if ev:
            self.emit(ev)

    def _run(self) -> None:
        err = None
        blk = max(1024, self.fs // BLOCKS_PER_SEC)
        try:
            while not self.stop_evt.is_set():
                tgt = self.target(self.clock.now())
                if self.pending is None and abs(tgt - (self.hw_center + self.off0)) > RETUNE_STEP_HZ:
                    new = tgt - self.off0
                    try:
                        self.dev.retune(new)
                        self.retunes += 1
                        self.pending = (self.n + self.latency, new)
                        self.hw_center = new
                    except TuningRefused:             # shared receiver that cannot move: the mixer follows the Doppler alone
                        pass
                iq = self.dev.read(blk)
                if self.stop_evt.is_set():
                    break
                if self.pending is not None and self.pending[0] < self.n + blk:
                    k = max(0, self.pending[0] - self.n)
                    self._feed(iq[:k], self.eff_center, tgt)
                    self.eff_center, self.pending = self.pending[1], None
                    self._feed(iq[k:], self.eff_center, tgt)
                else:
                    self._feed(iq, self.eff_center, tgt)
                self.n += blk
                self.stats["level_db"] = round(float(self.decoder.level_db()), 1)
                self.stats["status"] = getattr(self.decoder, "status_text", "") or ""
        except Exception as e:                    # device died or was closed under us
            if not self.stop_evt.is_set():
                log.warning("sat session stopped: %s", e, exc_info=True)
                err = str(e) or type(e).__name__
        try:
            ev = self.decoder.finish()
            if ev:
                self.emit(ev)
        except Exception as e:
            log.warning("decoder finish failed: %s", e, exc_info=True)
        for w in (self.wav, self.iqw):
            if w is not None:
                w.close()
        self.on_end(err)
