"""Plug-in interface of the satellite app's decoders.

A decoder is any object with the shape of :class:`Decoder`::

    dec = SomeDecoder(sample_rate=1920000, offset_hz=0.0, **options)
    events = dec.feed(iq_chunk)          # complex64 IQ straight from the receiver, any chunk size
    dec.set_offset(hz)                   # the carrier moved inside the captured band (Doppler / retune)
    events += dec.finish()               # end of the pass: flush partial images

``feed`` returns a (possibly empty) list of :class:`Event`; ``kind`` values used by the app UI:

* ``"status"``  {"text": str, ...}                 progress / lock information, shown as a one-liner
* ``"image_start"`` {"mode", "width", "height", ...}
* ``"rows"``    {"y0": int, "rows": uint8 array (k, W, 3)}   live preview, rows ``y0 .. y0+k-1`` of the current image
* ``"image"``   {"image": uint8 array (H, W, 3), "mode", "complete": bool, "meta": {...}}   a finished (or aborted) image

Decoders live in ``decoders/<name>.py`` and are registered in ``decoders/__init__.py``; a decoder that needs a
specific receiver sample rate says so with the class attribute ``preferred_rate``.
"""
from __future__ import annotations

import math
from fractions import Fraction

import numpy as np

from ..events import Event
from ...fm.dsp import AUDIO_RATE, Demodulator, Resampler, lowpass_taps


class Decoder:
    """Abstract plug-in decoder (see the module docstring)."""

    name = "decoder"
    title = "Decoder"
    preferred_rate = 1_024_000          # receiver sample rate this decoder wants (Hz)
    audio = False                       # True if the decoder produces audio for monitoring/recording (``last_audio``)

    def __init__(self, sample_rate: float, offset_hz: float = 0.0, **options) -> None:
        self.sample_rate = float(sample_rate)
        self.offset_hz = float(offset_hz)
        self.last_audio: np.ndarray | None = None       # 48 kHz mono float32 of the last chunk (if ``audio``)

    def set_offset(self, hz: float) -> None:
        self.offset_hz = float(hz)

    def feed(self, iq: np.ndarray) -> list[Event]:
        raise NotImplementedError

    def finish(self) -> list[Event]:
        return []

    def level_db(self) -> float:
        return -130.0


class FmFront:
    """IQ -> FM-demodulated audio at ``out_rate`` for the image decoders (SSTV, APT).

    Reuses the FM app's channelizer (VFO mixer, decimating FIR, quadrature discriminator) and resamples its 48 kHz audio to
    ``out_rate``.  ``speed`` > 1 is for the demo: the signal was generated ``speed`` times too fast, so the audio is slowed
    down (rate conversion by ``speed``) and every tone and timing is back at its nominal value for the decoder.
    """

    def __init__(self, sample_rate: float, offset_hz: float, bandwidth_hz: float, out_rate: int, speed: int = 1) -> None:
        self.out_rate, self.speed = int(out_rate), max(1, int(speed))
        self.demod = Demodulator(sample_rate, "nfm", offset_hz, bandwidth_hz)
        frac = Fraction(self.out_rate * 1, AUDIO_RATE) * self.speed        # 48000/speed -> out_rate
        up, down = frac.numerator, frac.denominator
        if (up, down) == (1, 1):
            self.rs = None
        else:
            cutoff = 0.45 * min(AUDIO_RATE, self.out_rate * self.speed)
            self.rs = Resampler(lowpass_taps(AUDIO_RATE * up, cutoff, cutoff * 1.25, atten=55.0), up, down)
        self.dc = 0.0

    def set_offset(self, hz: float) -> None:
        self.demod.set_offset(hz)

    @property
    def level_db(self) -> float:
        return self.demod.level_db

    def process(self, iq: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Returns (audio at 48 kHz for monitoring, audio at out_rate for decoding)."""
        a48 = self.demod.process(iq)
        if len(a48) == 0:
            return a48, a48
        out = a48 if self.rs is None else self.rs.process(a48)
        return a48, out
