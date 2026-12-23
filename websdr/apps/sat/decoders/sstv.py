"""SSTV plug-in: IQ -> FM audio (24 kHz) -> ``SstvDecoder``."""
from __future__ import annotations

import numpy as np

from ..sstv import AUDIO_RATE, MODES, SstvDecoder
from .base import Decoder, Event, FmFront


class SstvPlugin(Decoder):
    name = "sstv"
    title = "SSTV (slow-scan TV)"
    audio = True
    preferred_rate = 1_024_000
    modes = tuple(MODES)

    def __init__(self, sample_rate: float, offset_hz: float = 0.0, mode: str | None = None, slant: bool = False,
                 bandwidth_hz: float = 16000.0, speed: int = 1, **_ignored) -> None:
        super().__init__(sample_rate, offset_hz)
        self.front = FmFront(sample_rate, offset_hz, bandwidth_hz, AUDIO_RATE, speed=speed)
        self.core = SstvDecoder(AUDIO_RATE, mode=mode, slant=slant)

    def set_offset(self, hz: float) -> None:
        super().set_offset(hz)
        self.front.set_offset(hz)

    def set_mode(self, name: str | None) -> None:
        self.core.set_mode(name)

    def level_db(self) -> float:
        return self.front.level_db

    def feed(self, iq: np.ndarray) -> list[Event]:
        a48, a = self.front.process(iq)
        self.last_audio = a48
        return self.core.feed_audio(a) if len(a) else []

    def finish(self) -> list[Event]:
        return self.core.finish()

    @property
    def status_text(self) -> str:
        return self.core.status_text
