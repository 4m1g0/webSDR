"""DSP kernels shared by the devices and the apps.  Every receiver runs them on its full sample rate, so with several radios
at once their cost decides how many fit in one process (numpy releases the GIL inside them).
"""
from __future__ import annotations

import numpy as np

from . import native

_BLOCK = 24                              # input samples per matrix row, at least (small decimations share one row)


def iq_from_u8(raw) -> np.ndarray:
    """Interleaved cu8 bytes (RTL-SDR) -> complex64, |x| <= ~1."""
    lib = native.get("dsp")
    if lib:
        b = np.frombuffer(raw, dtype=np.uint8)
        y = np.empty(len(b) // 2, dtype=np.complex64) if len(b) % 2 == 0 else np.empty(len(b), dtype=np.float32)
        lib.dsp_u8(b.ctypes.data, len(b), y.ctypes.data)
        return y.view(np.complex64)
    x = np.frombuffer(raw, dtype=np.uint8).astype(np.float32)
    x -= 127.5
    x /= 127.5
    return x.view(np.complex64)


def iq_from_int(raw, dtype, full_scale: float) -> np.ndarray:
    """Interleaved signed integer IQ (``np.int8``, ``"<i2"``) -> complex64."""
    x = np.frombuffer(raw, dtype=dtype).astype(np.float32)
    x /= full_scale
    return x.view(np.complex64)


class NativeFir:
    """The taps of a polyphase FIR as ``dsp_fir`` (native/dsp.c) wants them.  Stateless.

    ``run(lib, buf, first, down, count)``: output j is ``sum_i taps[i] * u[first + j * down - i]``, where u is ``buf`` with ``up - 1`` zeros after
    each sample; samples outside ``buf`` count as zeros.  ``buf`` is complex64 or float32, always of the same type.
    """

    def __init__(self, taps, up: int = 1) -> None:
        self._h, self.up, self._t = np.asarray(taps, dtype=np.float32), int(up), {}

    def _table(self, w: int) -> np.ndarray:
        n = -(-len(self._h) // self.up)
        n = -(-n * w // 16) * 16 // w
        h = np.zeros(n * self.up, dtype=np.float32)
        h[:len(self._h)] = self._h
        self._t[w] = t = np.ascontiguousarray(np.repeat(h.reshape(n, self.up).T[:, ::-1], w, axis=1))
        return t

    def run(self, lib, buf: np.ndarray, first: int, down: int, count: int) -> np.ndarray:
        w = 2 if buf.dtype == np.complex64 else 1
        t = self._t.get(w)
        if t is None:
            t = self._table(w)
        buf, y = np.ascontiguousarray(buf), np.empty(max(count, 0), dtype=buf.dtype)
        if lib.dsp_fir(buf.ctypes.data, len(buf), w, t.ctypes.data, t.shape[1] // w, self.up, down, first, count, y.ctypes.data):
            raise MemoryError
        return y


class FirDecimator:
    """Real FIR low-pass + decimation of complex64 samples as one matrix product.

    ``run(buf, start, count)`` returns ``y[j] = sum_i taps[i] * buf[start + j * down - i]`` for ``j < count``; samples outside
    ``buf`` count as zeros.  Same result as ``scipy.signal.upfirdn(taps, buf, 1, down)`` to float32 rounding, several times
    faster.  Stateless: the caller keeps the history.
    """

    def __init__(self, taps, down: int) -> None:
        h = np.asarray(taps, dtype=np.float32)
        d = self.down = int(down)
        r = self._r = max(1, -(-_BLOCK // d))                       # outputs per row
        b = self._b = d * r                                         # input samples per row
        k = self._k = -(-(len(h) + (r - 1) * d) // b)               # rows each output depends on
        g = np.zeros((2 * b, 2 * k * r), dtype=np.float32)          # (re, im interleaved) x (row, output, re / im)
        t = np.arange(k * b)
        for j in range(r):
            i = (j - r + 1) * d - 1 + k * b - t                     # tap applied to sample t of the window of output j
            ok = (i >= 0) & (i < len(h))
            row, pos = t[ok] // b, t[ok] % b
            g[2 * pos, 2 * (row * r + j)] = h[i[ok]]
            g[2 * pos + 1, 2 * (row * r + j) + 1] = h[i[ok]]
        self._g = g
        self._native = NativeFir(h)

    def run(self, buf: np.ndarray, start: int, count: int) -> np.ndarray:
        if count <= 0:
            return np.zeros(0, dtype=np.complex64)
        lib = native.get("dsp")
        if lib:
            return self._native.run(lib, np.asarray(buf, dtype=np.complex64), start, self.down, count)
        r, b, k = self._r, self._b, self._k
        rows = -(-count // r)
        a = start + (r - 1) * self.down + 1 - k * b
        e = a + (rows + k - 1) * b
        x = buf[max(a, 0):max(e, 0)]
        lo, hi = max(0, -a), max(0, e - max(len(buf), 0))
        if lo or hi:
            pad = np.zeros(e - a, dtype=np.complex64)
            pad[lo:lo + len(x)] = x
            x = pad
        x = np.ascontiguousarray(x, dtype=np.complex64)
        p = x.view(np.float32).reshape(-1, 2 * b) @ self._g
        w = 2 * r
        y = p[:rows, :w].copy()
        for i in range(1, k):
            y += p[i:i + rows, i * w:(i + 1) * w]
        return y.view(np.complex64).ravel()[:count]
