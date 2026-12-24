"""Meteor-M LRPT plug-in: adapts ``websdr.apps.sat.lrpt.LrptDecoder`` (written separately) to the decoder interface.

The LRPT decoder takes complex baseband IQ at >= ~100 kHz centred on the carrier; this wrapper mixes the signal to
baseband, low-pass filters and decimates to 130-200 kHz and hands the result to ``LrptDecoder.feed``.  ``available()`` is
False when the package cannot be imported, in which case the app lists LRPT as "decoder not installed".
"""
from __future__ import annotations

import math

import numpy as np

from .... import native
from ...fm.dsp import Resampler, lowpass_taps
from .base import Decoder, Event

try:                                    # the package is developed independently of this app
    from ..lrpt import LrptDecoder
except Exception:                       # ImportError, or a broken half-written module
    LrptDecoder = None                  # type: ignore[assignment,misc]


def available() -> bool:
    return LrptDecoder is not None


class LrptPlugin(Decoder):
    name = "lrpt"
    title = "Meteor LRPT"
    audio = False
    preferred_rate = 1_920_000
    PREVIEW_PERIOD = 3.0                # seconds of input between preview updates

    def __init__(self, sample_rate: float, offset_hz: float = 0.0, **options) -> None:
        if LrptDecoder is None:
            raise RuntimeError("the LRPT decoder package (websdr/apps/sat/lrpt) is not available")
        super().__init__(sample_rate, offset_hz)
        self.m = max(1, int(sample_rate // 150000.0))
        self.fs_out = sample_rate / self.m
        self.dec_taps = lowpass_taps(sample_rate, 85000.0, max(self.fs_out - 85000.0, 100000.0), atten=50.0)
        self.rs = Resampler(self.dec_taps, 1, self.m)
        self.core = LrptDecoder(self.fs_out, **{k: v for k, v in options.items() if k in ("modulation", "diff", "max_cfo")})
        self._phase = 0.0
        self._lines_sent = 0
        self._since = 0.0
        self._level = -130.0

    def level_db(self) -> float:
        return self._level

    def feed(self, iq: np.ndarray) -> list[Event]:
        n = len(iq)
        w = -2.0 * math.pi * self.offset_hz / self.sample_rate
        if lib := native.get("lrpt"):
            x, mixed = np.ascontiguousarray(iq, dtype=np.complex64), np.empty(n, dtype=np.complex64)
            lib.lrpt_mix(x.ctypes.data, n, self._phase, w, mixed.ctypes.data)
        else:
            mixed = np.asarray(iq, np.complex64) * np.exp(1j * (self._phase + w * np.arange(n))).astype(np.complex64)
        self._phase = (self._phase + w * n) % (2 * math.pi)
        y = self.rs.process(mixed)
        if len(y) == 0:
            return []
        self._level = 10.0 * math.log10(float(np.mean(y.real ** 2 + y.imag ** 2)) + 1e-13)
        self.core.feed(y)
        self._since += n / self.sample_rate
        ev: list[Event] = []
        if self._since >= self.PREVIEW_PERIOD:
            self._since = 0.0
            ev += self._preview()
        return ev

    def _status(self) -> dict:
        try:
            return self.core.status()
        except Exception:
            return {}

    def _preview(self) -> list[Event]:
        st = self._status()
        ev = [Event("status", {"text": self._status_text(st), "lrpt": {k: st.get(k) for k in
              ("state", "locked", "snr_db", "frames_ok", "frames_bad", "lines", "cfo_hz")}})]
        try:
            imgs = self.core.images()
        except Exception:
            imgs = {}
        if imgs:
            from ..lrpt import composite
            h = min(a.shape[0] for a in imgs.values())
            if h > self._lines_sent:
                if self._lines_sent == 0:
                    w = next(iter(imgs.values())).shape[1]
                    ev.insert(0, Event("image_start", {"mode": "Meteor LRPT", "width": w, "height": None}))
                part = {k: a[self._lines_sent:h] for k, a in imgs.items()}
                rows = composite(part, 66, 65, 64, equalize=False)
                if len(rows):
                    ev.append(Event("rows", {"y0": self._lines_sent, "rows": rows}))
                self._lines_sent = h
        return ev

    @staticmethod
    def _status_text(st: dict) -> str:
        if not st:
            return "LRPT"
        snr = st.get("snr_db")
        return f"LRPT {st.get('state', '?')}" + (f", SNR {snr:.1f} dB" if snr is not None else "") + \
            f", {st.get('lines', 0)} lines"

    def finish(self) -> list[Event]:
        try:
            getattr(self.core, "flush", lambda: None)()
            imgs = self.core.images()
        except Exception:
            imgs = {}
        if not imgs:
            return []
        from ..lrpt import composite
        rgb = composite(imgs, 66, 65, 64)
        if len(rgb) < 4:
            return []
        extra = {f"apid{k}": v for k, v in imgs.items()}
        meta = {"mode": "Meteor LRPT", "status": {k: v for k, v in self._status().items()
                                                   if isinstance(v, (int, float, str, bool, type(None)))}}
        self._lines_sent = 0
        return [Event("image", {"image": rgb, "mode": "Meteor LRPT", "complete": True, "meta": meta, "extra": extra})]
