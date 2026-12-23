"""NOAA APT plug-in: IQ -> wide-FM audio (20.8 kHz) -> ``AptDecoder``."""
from __future__ import annotations

import numpy as np

from ..apt import AptDecoder
from .base import Decoder, Event, FmFront

AUDIO = 20800


class AptPlugin(Decoder):
    name = "apt"
    title = "NOAA APT"
    audio = True
    preferred_rate = 1_024_000

    def __init__(self, sample_rate: float, offset_hz: float = 0.0, bandwidth_hz: float = 40000.0, speed: int = 1,
                 **_ignored) -> None:
        super().__init__(sample_rate, offset_hz)
        self.front = FmFront(sample_rate, offset_hz, bandwidth_hz, AUDIO, speed=speed)
        self.core = AptDecoder(AUDIO)

    def set_offset(self, hz: float) -> None:
        super().set_offset(hz)
        self.front.set_offset(hz)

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
