"""Finds sondes in the captured band and decodes several at once.

Everything is counted in batches of the channelizer (about 0.19 s of signal), never in wall time, so the outcome only depends on the
samples.  A new channel tries all formats; the first that decodes keeps it.
"""
from __future__ import annotations

from .dfm import Dfm
from .dsp import BASE_BINS, BATCH, CarrierFinder, Channelizer
from .imet import Imet
from .meteomodem import Meteomodem
from .rs41 import Rs41

BAND = (400.05e6, 406.1e6)
FORMATS = ((Rs41, 6e3, 1), (Dfm, 6e3, 1), (Meteomodem, 14e3, 2), (Imet, 8e3, 1))             # decoder, half pass band, x 48 kHz
MAX_CHANNELS = 8
TRY_SECONDS, RETRY_SECONDS, LOST_SECONDS = 15.0, 60.0, 45.0
MEMORY = 64                              # calibration tables kept


class Channel:
    def __init__(self, rx: "Receiver", freq: float, manual: bool, now: int) -> None:
        self.rx, self.freq, self.manual, self.born, self.last = rx, freq, manual, now, now
        self.snr: float | None = None
        self.width: float | None = None
        self.serial: str | None = None
        self.locked: str | None = None
        self.all_formats()

    def all_formats(self) -> None:
        self.locked = None
        self.dec = []
        for cls, half, m in FORMATS:
            d = cls(self.rx.memory)
            self.dec.append([d, d.modem(self.rx.ch.bin_hz * BASE_BINS * m), (half, m), 0])

    def tune(self, freq: float) -> None:
        ch = self.rx.ch
        dk = ch.bin_of(freq - self.rx.center) - ch.bin_of(self.freq - self.rx.center)
        self.freq = freq
        for d in self.dec if dk else ():
            d[1].shift(dk * ch.bin_hz)

    def run(self, first: int, spec) -> list[dict]:
        rx, out, cache = self.rx, [], {}
        k = rx.ch.bin_of(self.freq - rx.center)
        base = rx.center + k * rx.ch.bin_hz
        error = None
        for entry in self.dec:
            dec, modem, key, _ = entry
            if key not in cache:
                cache[key] = rx.ch.extract(first, spec, k, rx.filters[key])
            for msg, off, level, _pos in modem.push(cache[key]):
                entry[3] += 1
                self.last = first
                error = base + off
                if entry[3] >= 2 or msg.get("ecc", -1) >= 0 and dec.name == "RS41":
                    self.locked = dec.name
                if msg:
                    if not msg["serial"]:                      # iMet: 100 kHz channels
                        msg["serial"] = f"IMET-{error / 1e6:.1f}"
                    self.serial = msg["serial"]
                    out.append({**msg, "freq": error, "level_db": float(level), "snr_db": self.snr})
        if self.locked and len(self.dec) > 1:
            self.dec = [d for d in self.dec if d[0].name == self.locked]
        if error is not None and abs(error - self.freq) > 500:         # follows the drift of the transmitter
            self.tune(error)
        return out

    def info(self) -> dict:
        return {"freq": round(self.freq), "type": self.locked, "serial": self.serial, "manual": self.manual,
                "snr_db": None if self.snr is None else round(self.snr, 1), "width": self.width and round(self.width)}


class Receiver:
    def __init__(self, center_hz: float, fs: float, memory: dict | None = None, auto: bool = True, manual: float | None = None,
                 max_channels: int = MAX_CHANNELS) -> None:
        self.center, self.memory, self.auto, self.max = float(center_hz), {} if memory is None else memory, auto, max_channels
        self.ch = Channelizer(fs)
        self.finder = CarrierFinder(self.ch)
        self.filters = {(half, m): self.ch.filter(half, BASE_BINS * m) for _, half, m in FORMATS}
        self.per_s = self.ch.fs / self.ch.hop                  # hops per second
        self.channels: list[Channel] = []
        self.carriers: list[dict] = []
        self.tried: list[tuple[float, float]] = []             # (frequency, hop) of carriers that were not sondes
        self.set_manual(manual)

    def set_manual(self, freq: float | None) -> None:
        self.channels = [c for c in self.channels if not c.manual]
        if freq is not None and self.inside(freq):
            near = [c for c in self.channels if abs(c.freq - freq) < 5e3]
            if near:
                near[0].manual = True
            else:
                self._room()
                self.channels.append(Channel(self, freq, True, self.ch.hops))

    def set_auto(self, on: bool) -> None:
        self.auto = on
        if not on:
            self.channels = [c for c in self.channels if c.manual]

    def inside(self, freq: float) -> bool:
        return abs(freq - self.center) < self.ch.fs * 0.48

    def process(self, iq) -> list[dict]:
        out = []
        for first, spec in self.ch.push(iq):
            for c in list(self.channels):
                out += c.run(first, spec)
            if self.finder.push(spec):
                self._manage(first + BATCH)
        while len(self.memory) > MEMORY:
            self.memory.pop(next(iter(self.memory)))
        return out

    def _room(self) -> bool:
        if len(self.channels) < self.max:
            return True
        idle = [c for c in self.channels if not c.manual and not c.locked]
        if idle and self.ch.hops - min(c.born for c in idle) > 8 * self.per_s:
            self._drop(min(idle, key=lambda c: c.born))
            return True
        return False

    def _drop(self, c: Channel) -> None:
        self.channels.remove(c)
        if not c.locked:
            self.tried.append((c.freq, self.ch.hops))

    def _manage(self, now: int) -> None:
        f0 = self.center
        self.carriers = [{"freq": f0 + c["offset_hz"], "width": c["width_hz"], "snr_db": c["snr_db"]} for c in self.finder.carriers()]
        self.tried = [t for t in self.tried if now - t[1] < RETRY_SECONDS * self.per_s][-200:]
        free = [c for c in self.carriers if BAND[0] <= c["freq"] <= BAND[1]]
        for c in list(self.channels):
            near = [q for q in self.carriers if abs(q["freq"] - c.freq) < (9e3 if c.manual and not c.locked else 6e3)]
            best = max(near, key=lambda q: q["snr_db"]) if near else None
            c.snr, c.width = (best["snr_db"], best["width"]) if best else (None, c.width)
            free = [q for q in free if q not in near]
            quiet = (now - c.last) / self.per_s
            if not c.locked and best and abs(best["freq"] - c.freq) > 900:
                c.tune(best["freq"])
            if c.locked and quiet > LOST_SECONDS:
                if c.manual:
                    c.all_formats()
                    c.last = now
                else:
                    self._drop(c)
            elif not c.locked and not c.manual and quiet > TRY_SECONDS:
                self._drop(c)
        seen: dict[str, Channel] = {}
        for c in sorted(self.channels, key=lambda c: (not c.manual, -(c.snr or 0))):          # the same sonde twice (skirts, images)
            if c.serial and c.locked and c.serial in seen and not c.manual:
                self.channels.remove(c)
            elif c.serial:
                seen[c.serial] = c
        if self.auto:
            for q in sorted(free, key=lambda q: -q["snr_db"]):
                if any(abs(q["freq"] - t[0]) < 4e3 for t in self.tried) or any(abs(q["freq"] - c.freq) < 6e3 for c in self.channels):
                    continue
                if not self._room():
                    break
                c = Channel(self, q["freq"], False, now)
                c.snr, c.width = q["snr_db"], q["width"]
                self.channels.append(c)
