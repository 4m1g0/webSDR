"""Follow-listen companion: one extra receiver tuned to a signal found by the sweeper, demodulated with the FM app's
`Demodulator` and delivered as 48 kHz 'A' frames (same format as the FM app)."""
from __future__ import annotations

import logging
import struct
import threading
import time

import numpy as np

from ..fm.dsp import AUDIO_RATE, Demodulator

log = logging.getLogger("websdr.sweep.follow")

RATE = 1024000                      # light on CPU, plenty for WFM (fs1 204.8 kHz) and narrow modes
CHUNK = RATE // 20                  # 50 ms of IQ per read
FRAME_SAMPLES = AUDIO_RATE // 20
OFFSET_FRAC = 0.2                   # target sits this fraction of the rate above the tuner centre (off the DC spike)
HEADROOM = 0.38                     # retarget without retuning while the target is within this fraction of the rate
_AUDIO_HDR = struct.Struct("<BIB")
MODES = ("wfm", "nfm", "am")


def guess_mode(freq_hz: float, bw_hz: float | None = None) -> str:
    """WFM for wide signals, AM in the airband (118-137 MHz), NFM otherwise."""
    if bw_hz is not None and bw_hz >= 100e3:
        return "wfm"
    if 118e6 <= freq_hz <= 137e6:
        return "am"
    return "nfm"


class Follower:
    """Owns one opened device and a reader thread that demodulates the current target."""

    def __init__(self, slot, dev, on_frames, on_error) -> None:
        self.slot, self.dev = slot, dev
        self._on_frames, self._on_error = on_frames, on_error     # called from the reader thread
        self.freq_hz: float | None = None
        self.mode = "nfm"
        self.bandwidth_hz: float | None = None
        self.squelch_db: float | None = None
        self.level_db = -130.0
        self.squelch_open = True
        self.frames = 0
        self.started = time.monotonic()
        self._lock = threading.Lock()
        self._pending = None
        self._stop = threading.Event()
        self._center: float | None = None
        self._thread = threading.Thread(target=self._run, name="sweep-follow", daemon=True)

    def start(self, freq_hz: float, mode: str, bandwidth_hz: float | None = None) -> None:
        self.retarget(freq_hz, mode, bandwidth_hz)
        self._thread.start()

    def retarget(self, freq_hz: float, mode: str, bandwidth_hz: float | None = None) -> None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        with self._lock:
            self._pending = (float(freq_hz), mode, bandwidth_hz)
            self.freq_hz, self.mode, self.bandwidth_hz = float(freq_hz), mode, bandwidth_hz

    def set_squelch(self, db: float | None) -> None:
        self.squelch_db = None if db is None else float(db)

    def stop(self) -> None:
        self._stop.set()

    def join(self, timeout: float = 3.0) -> bool:
        if self._thread.is_alive():
            self._thread.join(timeout)
        return not self._thread.is_alive()

    def info(self) -> dict:
        return {"active": not self._stop.is_set(), "freq_hz": self.freq_hz, "mode": self.mode,
                "bandwidth_hz": self.bandwidth_hz, "level_db": round(self.level_db, 1), "squelch_db": self.squelch_db,
                "open": self.squelch_open, "slot": self.slot.id, "name": getattr(self.dev, "name", "")}

    def _run(self) -> None:
        dev = self.dev
        demod: Demodulator | None = None
        carry = np.zeros((0,), dtype=np.float32)
        ch = 1
        skip = 0
        try:
            while not self._stop.is_set():
                with self._lock:
                    pend, self._pending = self._pending, None
                if pend is not None:
                    freq, mode, bw = pend
                    if self._center is None or abs(freq - self._center) > HEADROOM * RATE:
                        self._center = freq + OFFSET_FRAC * RATE
                        dev.retune(self._center)
                        skip = int(getattr(dev, "retune_latency_samples", 0)) + CHUNK + int(0.03 * RATE)
                    if demod is None:
                        demod = Demodulator(RATE, mode, freq - self._center, bw, self.squelch_db, 50.0)
                        demod.set_rds(False)
                    else:
                        demod.configure(mode=mode, bandwidth_hz=bw)
                        demod.set_offset(freq - self._center)
                    carry = np.zeros((0,), dtype=np.float32)
                x = dev.read(CHUNK)
                if self._stop.is_set():
                    break
                if skip > 0:
                    skip -= len(x)
                    continue
                if demod is None:
                    continue
                demod.squelch_db = self.squelch_db
                out = demod.process(x)
                self.level_db, self.squelch_open = float(demod.level_db), bool(demod.squelch_open)
                if out.size == 0:
                    continue
                nch = 1 if out.ndim == 1 else out.shape[1]
                if nch != ch:
                    ch, carry = nch, np.zeros((0,) if nch == 1 else (0, nch), dtype=np.float32)
                buf = np.concatenate((carry, out))
                n = len(buf) // FRAME_SAMPLES * FRAME_SAMPLES
                hdr = _AUDIO_HDR.pack(ord("A"), AUDIO_RATE, ch)
                frames = [hdr + np.clip(buf[i:i + FRAME_SAMPLES] * 32767.0, -32768, 32767).astype("<i2").tobytes()
                          for i in range(0, n, FRAME_SAMPLES)]
                carry = buf[n:]
                if frames:
                    self.frames += len(frames)
                    self._on_frames(frames)
        except Exception as e:
            if not self._stop.is_set():
                log.warning("follow reader stopped: %s", e)
                self._on_error(str(e) or type(e).__name__)
