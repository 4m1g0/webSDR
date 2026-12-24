"""The ``--max-rate`` option: a limit for the sample rate of the receivers, for small computers.

Without it every app uses the rate it likes best.  With it, an app takes the highest of its rates that is not above the limit.  An app that needs more
than the limit to work at all (ADS-B) goes on with its lowest rate: opening it is the user's choice.
"""
from __future__ import annotations

LOWEST = 250_000                         # below this an RTL-SDR does not sample
limit: int | None = None                 # samples per second


def parse(text: str) -> int:
    """``1024000``, ``1024k`` or ``1.024M``."""
    t = text.strip().lower()
    k = {"k": 1e3, "m": 1e6}.get(t[-1:], 1.0)
    n = round(float(t[:-1] if k > 1 else t) * k)
    if n < LOWEST:
        raise ValueError(f"at least {LOWEST}")
    return n


def under(rates) -> tuple[int, ...]:
    """The rates that may be used: those within the limit, or else the lowest one."""
    return tuple(r for r in rates if limit is None or r <= limit) or (min(rates),)


def pick(rate: int, rates) -> int:
    """``rate``, or the highest of ``rates`` within the limit if it is above it."""
    return rate if limit is None or rate <= limit else max((r for r in under(rates) if r <= rate), default=rate)
