"""Small pictures for the assistant (spectrograms, envelopes) without a plotting library."""
from __future__ import annotations

import base64
import struct
import zlib

import numpy as np

_STOPS = np.array([[0, 0, 20], [40, 20, 110], [170, 40, 110], [245, 130, 40], [255, 250, 190]], np.float32)
LINE, GRID, BACK = (90, 200, 255), (45, 50, 60), (15, 17, 22)


def encode(rgb: np.ndarray) -> bytes:
    h, w = rgb.shape[:2]
    raw = np.empty((h, 1 + 3 * w), np.uint8)
    raw[:, 0] = 0
    raw[:, 1:] = rgb.reshape(h, 3 * w)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw.tobytes(), 6)) + chunk(b"IEND", b""))


def block(rgb: np.ndarray) -> dict:
    """MCP content block."""
    return {"type": "image", "data": base64.b64encode(encode(rgb)).decode(), "mimeType": "image/png"}


def _fit(a: np.ndarray, n: int, axis: int) -> np.ndarray:
    """``n`` rows/columns: the strongest of each group when shrinking (a short burst must not vanish), repeated when growing."""
    m = a.shape[axis]
    if m > n:
        return np.maximum.reduceat(a, (np.arange(n) * m) // n, axis=axis)
    return np.take(a, (np.arange(n) * m) // n, axis=axis)


def heat(v: np.ndarray, width: int = 800, height: int = 260) -> np.ndarray:
    """2-D array -> RGB, dark at the median, bright at the maximum; row 0 on top."""
    v = _fit(_fit(np.asarray(v, np.float32), width, 1), height, 0)
    lo, hi = float(np.median(v)), float(v.max())
    x = np.clip((v - lo) / max(hi - lo, 1e-6), 0, 1) * (len(_STOPS) - 1)
    i = np.minimum(x.astype(int), len(_STOPS) - 2)
    f = (x - i)[..., None]
    return (_STOPS[i] * (1 - f) + _STOPS[i + 1] * f).astype(np.uint8)


def plot(y: np.ndarray, width: int = 800, height: int = 200) -> np.ndarray:
    """Curve, highest value on top, with a line every quarter of the height."""
    y = _fit(np.nan_to_num(np.asarray(y, np.float32)), width, 0)
    lo, hi = float(y.min()), float(y.max())
    row = np.clip(((hi - y) / max(hi - lo, 1e-6) * (height - 1)).astype(int), 0, height - 1)
    img = np.empty((height, width, 3), np.uint8)
    img[:] = BACK
    img[:: max(1, height // 4)] = GRID
    prev = np.concatenate([row[:1], row[:-1]])
    r = np.arange(height)[:, None]
    img[(r >= np.minimum(row, prev)) & (r <= np.maximum(row, prev))] = LINE
    return img
