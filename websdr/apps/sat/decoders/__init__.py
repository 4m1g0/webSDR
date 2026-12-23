"""Decoder plug-ins of the satellite app (see ``base.py`` for the interface)."""
from __future__ import annotations

from .apt import AptPlugin
from .base import Decoder, Event, FmFront
from .lrpt import LrptPlugin
from .lrpt import available as lrpt_available
from .sstv import SstvPlugin

REGISTRY = {"sstv": SstvPlugin, "apt": AptPlugin, "lrpt": LrptPlugin}


def available() -> dict[str, bool]:
    return {"sstv": True, "apt": True, "lrpt": lrpt_available()}


def create(name: str, sample_rate: float, offset_hz: float = 0.0, **options) -> Decoder:
    try:
        cls = REGISTRY[name]
    except KeyError:
        raise ValueError(f"unknown decoder {name!r}") from None
    return cls(sample_rate, offset_hz, **options)


__all__ = ["Decoder", "Event", "FmFront", "REGISTRY", "available", "create"]
