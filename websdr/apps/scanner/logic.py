"""Scan state machine, free of I/O and of any clock: every method takes ``now`` (seconds, any monotonic scale), so it
is tested with scripted measurements.

* `plan_windows`   groups the channel list into tuner windows (one retune measures every channel inside it).
* `Gate`           squelch with hysteresis + hang time of one transmission (open -> hang -> end).
* `ScanLogic`      which window to look at next (priority windows first when due), which channel of a window is a hit
                   (strongest, priority first, never a locked-out or busy channel) and the temporary lock-outs."""
from __future__ import annotations

from dataclasses import dataclass

from .channels import LOCKOUT_TOL_HZ, Channel

DC_GUARD_HZ = 1500.0        # the DC spike (3 interpolated bins) must stay this far outside every measured channel band


METER_FRAC = 0.7            # SNR is measured over this fraction of the channel width: a neighbour's edge must not trigger / hold a channel


def meter_bw(ch: Channel) -> float:
    return max(3000.0, METER_FRAC * ch.bw_hz)


def meter_shift(ch: Channel) -> float:
    """Where to look for the signal relative to the dial frequency: SSB voice sits above (USB) or below (LSB) the carrier."""
    return {"usb": 0.5, "lsb": -0.5}.get(ch.mode, 0.0) * min(ch.bw_hz, 3000.0)


@dataclass
class Window:
    center_hz: float
    channels: list[Channel]
    priority: bool = False
    index: int = 0

    @property
    def span(self) -> tuple[float, float]:
        return self.channels[0].freq_hz, self.channels[-1].freq_hz

    def offsets(self) -> list[float]:
        return [c.freq_hz - self.center_hz for c in self.channels]

    def meter_offsets(self) -> list[float]:
        return [c.freq_hz + meter_shift(c) - self.center_hz for c in self.channels]

    def meter_bws(self) -> list[float]:
        return [meter_bw(c) for c in self.channels]


def plan_windows(channels: list[Channel], sample_rate: float, usable_frac: float = 0.66) -> list[Window]:
    """Greedy partition of the sorted channel list into windows whose channels (and their bandwidth) fit in
    ``usable_frac`` of the sample rate; the centre avoids the DC spike."""
    budget = usable_frac * sample_rate
    out: list[Window] = []
    cur: list[Channel] = []

    def flush():
        if not cur:
            return
        lo, hi = cur[0].freq_hz - cur[0].bw_hz / 2, cur[-1].freq_hz + cur[-1].bw_hz / 2
        mid = (lo + hi) / 2
        c = mid
        for k in range(0, 97):                                   # nearest centre (1.25 kHz steps) with the DC spike between two measured bands
            for sign in ((1, -1) if k else (1,)):
                cand = mid + sign * k * 1250.0
                if (all(abs(ch.freq_hz + meter_shift(ch) - cand) >= meter_bw(ch) / 2 + DC_GUARD_HZ for ch in cur)
                        and max(hi - cand, cand - lo) <= 0.4 * sample_rate):
                    c = cand
                    break
            else:
                continue
            break
        out.append(Window(float(c), list(cur), any(ch.priority for ch in cur), len(out)))
        cur.clear()

    for ch in sorted(channels, key=lambda c: c.freq_hz):
        if cur and (ch.freq_hz + ch.bw_hz / 2) - (cur[0].freq_hz - cur[0].bw_hz / 2) > budget:
            flush()
        cur.append(ch)
    flush()
    return out


def priority_windows(windows: list[Window], sample_rate: float) -> list[Window]:
    """Windows made only of the priority channels (cheaper to revisit often than the mixed ones)."""
    pri = [c for w in windows for c in w.channels if c.priority]
    ws = plan_windows(pri, sample_rate)
    for w in ws:
        w.priority = True
    return ws


class Gate:
    """Squelch of one transmission.  Created when the transmission is detected (state ``open``).
    ``update(now, snr_db)`` returns ``"open"`` (record), ``"hang"`` (signal gone, still listening) or ``"end"``.
    The signal counts as gone when its SNR is below ``close_db`` or ``drop_db`` below the level this transmission had
    (a strong adjacent carrier left behind when the wanted signal stops must not keep the channel open)."""

    def __init__(self, now: float, close_db: float, hang_s: float, max_s: float, drop_db: float = 0.0) -> None:
        self.start = self.last_open = float(now)
        self.close_db, self.hang_s, self.max_s, self.drop_db = close_db, hang_s, max_s, drop_db
        self.state = "open"
        self.reason = ""
        self._sm: float | None = None
        self._ref = -1e9

    def threshold(self) -> float:
        return max(self.close_db, self._ref - self.drop_db) if self.drop_db > 0 else self.close_db

    def update(self, now: float, snr_db: float) -> str:
        if self.state == "end":
            return "end"
        if now - self.start >= self.max_s:
            self.state, self.reason = "end", "max duration"
        elif snr_db >= self.threshold():
            self.state = "open"
            self.last_open = now
            self._sm = snr_db if self._sm is None else 0.7 * self._sm + 0.3 * snr_db
            self._ref = max(self._sm, self._ref - 0.1)          # slow decay: a fading signal is followed
        elif now - self.last_open >= self.hang_s:
            self.state, self.reason = "end", "signal lost"
        else:
            self.state = "hang"
        return self.state


class ScanLogic:
    def __init__(self, channels: list[Channel], sample_rate: float, open_db: float = 9.0, priority_period_s: float = 2.0,
                 lockout=()) -> None:
        self.channels = list(channels)
        self.sample_rate = float(sample_rate)
        self.open_db = open_db
        self.priority_period_s = priority_period_s
        self.windows = plan_windows(self.channels, sample_rate)
        self.pri_windows = priority_windows(self.windows, sample_rate) if any(c.priority for c in self.channels) else []
        self.lockout: set[int] = {int(f) for f in lockout}
        self.temp_lock: dict[int, float] = {}          # freq -> expiry
        self.busy: set[int] = set()                    # channels being followed by another receiver
        self._next = 0
        self._next_pri = 0
        self._last_pri = -1e9
        self.cycles = 0

    # ---- lock-outs
    def _match(self, freq_hz: float, keys) -> bool:
        return any(abs(freq_hz - f) <= LOCKOUT_TOL_HZ for f in keys)

    def is_locked(self, freq_hz: float, now: float) -> bool:
        if self._match(freq_hz, self.lockout):
            return True
        for f, t in list(self.temp_lock.items()):
            if t <= now:
                del self.temp_lock[f]
        return self._match(freq_hz, self.temp_lock)

    def lock_out(self, freq_hz: float) -> None:
        self.lockout.add(int(round(freq_hz)))

    def unlock(self, freq_hz: float) -> None:
        for f in list(self.lockout):
            if abs(f - freq_hz) <= LOCKOUT_TOL_HZ:
                self.lockout.discard(f)
        for f in list(self.temp_lock):
            if abs(f - freq_hz) <= LOCKOUT_TOL_HZ:
                del self.temp_lock[f]

    def lock_temporarily(self, freq_hz: float, now: float, seconds: float) -> None:
        if seconds > 0:
            self.temp_lock[int(round(freq_hz))] = now + seconds

    def set_busy(self, freq_hz: float, busy: bool) -> None:
        f = int(round(freq_hz))
        (self.busy.add if busy else self.busy.discard)(f)

    # ---- what to look at
    def next_window(self, now: float) -> Window | None:
        """Round-robin over the windows; a priority window is interleaved whenever ``priority_period_s`` elapsed."""
        if not self.windows:
            return None
        if self.pri_windows and now - self._last_pri >= self.priority_period_s:
            w = self.pri_windows[self._next_pri % len(self.pri_windows)]
            self._next_pri += 1
            if self._next_pri % len(self.pri_windows) == 0:
                self._last_pri = now
            return w
        w = self.windows[self._next % len(self.windows)]
        self._next += 1
        if self._next % len(self.windows) == 0:
            self.cycles += 1
        return w

    def pick_hit(self, window: Window, snrs, now: float) -> tuple[Channel, float] | None:
        """The channel of ``window`` to listen to: priority channels first, then the strongest; needs ``open_db`` SNR;
        skips locked-out and busy channels.  ``snrs`` is indexable like ``window.channels``."""
        best: tuple | None = None
        for ch, s in zip(window.channels, snrs):
            if s < self.open_db or self.is_locked(ch.freq_hz, now) or self._match(ch.freq_hz, self.busy):
                continue
            key = (ch.priority, s)
            if best is None or key > best[0]:
                best = (key, ch, float(s))
        return None if best is None else (best[1], best[2])

    def priority_hit(self, window: Window, snrs, now: float, current: Channel) -> tuple[Channel, float] | None:
        """While listening to ``current`` (in its hang time): a priority channel of the same window that is active."""
        if current.priority:
            return None
        sel = [(c, s) for c, s in zip(window.channels, snrs) if c.priority and c.freq_hz != current.freq_hz]
        if not sel:
            return None
        sub = Window(window.center_hz, [c for c, _ in sel])
        return self.pick_hit(sub, [s for _, s in sel], now)


# time the engine spends per window: stale-sample discard after the retune + one chunk + a short dwell (samples)
WINDOW_SAMPLES = 131072 + 32768 + 10240 + 16384


def estimate_cycle(channels: list[Channel], sample_rate: float) -> dict:
    """Rough time of one pass over the channel list on one receiver (priority revisits and recordings not included)."""
    ws = plan_windows(channels, sample_rate)
    return {"channels": len(channels), "windows": len(ws), "cycle_s": round(len(ws) * WINDOW_SAMPLES / float(sample_rate), 1)}
