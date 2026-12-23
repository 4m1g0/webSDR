"""Event record shared by the decoders (see decoders/base.py for the kinds)."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Event:
    kind: str
    data: dict = field(default_factory=dict)
