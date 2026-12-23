"""IQ capture from a pooled receiver into the library (lossless signed 8-bit interleaved .cs8).

The recording runs in a thread that reads the ``SdrDevice`` (the same object the receive apps use).  RTL-SDR data is converted
exactly (the 8-bit unsigned samples xor 0x80); HackRF data is 8-bit already; any other radio (Pluto, demo) is first written as
float32 to a temporary file and then peak-normalised to int8, with the scale recorded in the sidecar."""
from __future__ import annotations

import os
import threading
import time

import numpy as np

from .library import Library, float_to_int8_file

SPEC_BINS = 128
DEFAULT_MAX_MB = 512
DEFAULT_MAX_S = 600


def to_int8_exact(x: np.ndarray, kind: str) -> bytes:
    """complex64 from the device -> interleaved int8 for the radios whose native samples are 8 bit."""
    out = np.empty(2 * len(x), np.float32)
    out[0::2], out[1::2] = x.real, x.imag
    if kind == "rtl":                                   # device gives (u8 - 127.5) / 127.5: undo it, then u8 ^ 0x80 == u8 - 128
        v = np.rint(out * 127.5 - 0.5)
    else:                                               # hackrf: int8 / 128
        v = np.rint(out * 128.0)
    return np.clip(v, -128, 127).astype(np.int8).tobytes()


class Capture:
    FIXED = ("rtl", "hackrf")

    def __init__(self, lib: Library, dev, slot, centre_hz: float, rate: int, gain, max_samples: int, duration_s=None,
                 name: str = "", note: str = "", on_end=None) -> None:
        self.lib, self.dev, self.slot = lib, dev, slot
        self.kind = getattr(dev, "kind", "") or slot.kind
        self.centre_hz, self.rate, self.gain = float(centre_hz), int(rate), gain
        self.limit = int(max_samples)
        self.dur_limit = None if duration_s is None else int(round(float(duration_s) * self.rate))
        self.name, self.note, self.on_end = name, note, on_end
        self.n = 0
        self.level_db = None
        self.peak_db = None
        self.spec = [0] * SPEC_BINS
        self.started = time.time()
        self.id = lib.new_id()
        self.reason: str | None = None
        self.error: str | None = None
        self.result: dict | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.fixed = self.kind in self.FIXED
        self._win = np.hanning(SPEC_BINS * 2).astype(np.float32)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="tx-capture", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 8.0) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout)

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self.result is None and self.error is None

    def info(self) -> dict:
        return {"id": self.id, "centre_hz": self.centre_hz, "sample_rate": self.rate, "gain": self.gain, "n_samples": self.n,
                "bytes": self.n * 2, "elapsed_s": self.n / self.rate, "level_db": self.level_db, "peak_db": self.peak_db,
                "spectrum": self.spec, "limit_s": self.limit / self.rate, "kind": self.kind, "source": getattr(self.dev, "name", ""),
                "started": self.started}

    def _run(self) -> None:
        reason, err = "stopped", None
        part = self.lib.part_path(self.id)
        tmpf = part.with_suffix(".cf32")
        out = open(tmpf if not self.fixed else part, "wb")
        block = max(4096, self.rate // 20)
        try:
            while not self._stop.is_set():
                want = block
                cap = self.limit if self.dur_limit is None else min(self.limit, self.dur_limit)
                if self.n >= cap:
                    reason = "duration reached" if self.dur_limit is not None and self.n >= self.dur_limit else "size limit reached"
                    break
                want = min(block, cap - self.n)
                x = self.dev.read(want)
                if self._stop.is_set() and len(x) == 0:
                    break
                if len(x) == 0:
                    raise RuntimeError("the receiver returned no data")
                self._stats(x)
                if self.fixed:
                    out.write(to_int8_exact(x, self.kind))
                else:
                    a = np.empty(2 * len(x), np.float32)
                    a[0::2], a[1::2] = x.real, x.imag
                    out.write(a.astype("<f4").tobytes())
                self.n += len(x)
        except Exception as e:
            reason, err = "error", str(e) or type(e).__name__
        finally:
            out.close()
            try:
                self.dev.close()
            except Exception:
                pass
        try:
            self.result = self._finish(reason, tmpf, part) if self.n else None
            if self.n == 0:
                self.lib.discard(self.id)
                tmpf.unlink(missing_ok=True)
                if err is None:
                    err = "nothing was recorded"
        except Exception as e:
            err = err or str(e)
        self.reason, self.error = reason, err
        if self.on_end:
            try:
                self.on_end(self)
            except Exception:
                pass

    def _stats(self, x: np.ndarray) -> None:
        if len(x) == 0:
            return
        p = float(np.mean(x.real ** 2 + x.imag ** 2))
        self.level_db = round(10 * np.log10(p + 1e-12), 1)
        pk = float(np.max(np.abs(x)))
        self.peak_db = round(20 * np.log10(pk + 1e-9), 1)
        if len(x) >= 2 * SPEC_BINS:
            z = x[: 2 * SPEC_BINS] * self._win
            db = 10 * np.log10(np.abs(np.fft.fftshift(np.fft.fft(z))) ** 2 / (2 * SPEC_BINS) ** 2 + 1e-12)
            db = db.reshape(SPEC_BINS, 2).max(axis=1)
            self.spec = [int(v) for v in np.clip((db + 100) * 2.55, 0, 255)]

    def _finish(self, reason: str, tmpf, part) -> dict:
        scale = 1.0
        if not self.fixed:
            info = float_to_int8_file(tmpf, part)
            scale = info["scale"]
            os.unlink(tmpf)
        meta = {"centre_hz": self.centre_hz, "sample_rate": self.rate, "gain": self.gain, "source": getattr(self.dev, "name", ""),
                "source_kind": self.kind, "start_time": self.started, "scale": scale, "origin": "capture", "name": self.name,
                "note": self.note, "end_reason": reason}
        return self.lib.commit(self.id, meta)
