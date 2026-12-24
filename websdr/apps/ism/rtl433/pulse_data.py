"""Pulse train container, ported from rtl_433 include/pulse_data.h / src/pulse_data.c.

Ported from rtl_433 (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark, (C) 2022 Christian W. Zuckschwerdt.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .constants import PD_MAX_PULSES

__all__ = ["PulseData"]


@dataclass
class PulseData:
    """A generic pulse train: ``pulse[i]`` is the width of the i-th pulse (high), ``gap[i]`` the width of the gap that
    follows it (low), both in **samples** at ``sample_rate`` (``pulse_data_t``). For data that is already in
    microseconds (rfraw, ``.ook`` files) use ``sample_rate = 1_000_000``.
    """

    pulse: list = field(default_factory=list)   #: widths of pulses (high) in samples
    gap: list = field(default_factory=list)     #: widths of gaps (low) in samples
    sample_rate: int = 250000                   #: sample rate the pulses are recorded with
    offset: int = 0                             #: offset of the first pulse in samples from the start of the stream
    depth_bits: int = 8                         #: sample depth in bits (8 for CU8)
    start_ago: int = 0                          #: start of the first pulse in samples before the end of the buffer
    end_ago: int = 0                            #: end of the last pulse in samples before the end of the buffer
    ook_low_estimate: int = 0                   #: estimate of the OOK low level (noise) at the start of the package
    ook_high_estimate: int = 0                  #: estimate of the OOK high level at the end of the package
    fsk_f1_est: int = 0                         #: estimate of the F1 (pulse) frequency, FSK (INT16_MAX = sample_rate/2)
    fsk_f2_est: int = 0                         #: estimate of the F2 (gap) frequency, FSK
    freq1_hz: float = 0.0
    freq2_hz: float = 0.0
    centerfreq_hz: float = 0.0
    range_db: float = 0.0
    rssi_db: float = 0.0
    snr_db: float = 0.0
    noise_db: float = 0.0
    train = None                                #: the widths as C arrays, only while a Runner goes through its decoders

    @property
    def num_pulses(self) -> int:
        return len(self.pulse)

    def clear(self) -> None:
        """``pulse_data_clear``: reset everything."""
        self.pulse = []
        self.gap = []
        self.offset = 0
        self.depth_bits = 0
        self.start_ago = self.end_ago = 0
        self.ook_low_estimate = self.ook_high_estimate = 0
        self.fsk_f1_est = self.fsk_f2_est = 0
        self.freq1_hz = self.freq2_hz = self.centerfreq_hz = 0.0
        self.range_db = self.rssi_db = self.snr_db = self.noise_db = 0.0

    def shift(self) -> None:
        """``pulse_data_shift``: shift out half of the pulse buffer to make room for more."""
        offs = PD_MAX_PULSES // 2
        del self.pulse[:offs]
        del self.gap[:offs]
        self.offset += offs

    def copy(self) -> "PulseData":
        c = PulseData(list(self.pulse), list(self.gap), self.sample_rate, self.offset, self.depth_bits,
                      self.start_ago, self.end_ago, self.ook_low_estimate, self.ook_high_estimate,
                      self.fsk_f1_est, self.fsk_f2_est, self.freq1_hz, self.freq2_hz, self.centerfreq_hz,
                      self.range_db, self.rssi_db, self.snr_db, self.noise_db)
        return c

    @classmethod
    def from_us(cls, pairs, sample_rate: int = 1_000_000) -> "PulseData":
        """Build from ``(pulse_us, gap_us)`` pairs (times in microseconds, converted to samples at ``sample_rate``)."""
        to_sample = sample_rate / 1e6
        pd = cls(sample_rate=sample_rate)
        for p, g in pairs:
            pd.pulse.append(int(to_sample * p))
            pd.gap.append(int(to_sample * g))
        return pd

    def to_us(self) -> list[tuple[float, float]]:
        k = 1e6 / self.sample_rate
        return [(p * k, g * k) for p, g in zip(self.pulse, self.gap)]

    def __len__(self) -> int:
        return len(self.pulse)
