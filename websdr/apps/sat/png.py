"""Minimal PNG encoder/decoder-free helpers (8-bit RGB / gray) so the app needs no imaging library."""
from __future__ import annotations

import struct
import zlib

import numpy as np


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def encode_png(img: np.ndarray, text: dict | None = None) -> bytes:
    """``img`` is uint8 (H, W) gray or (H, W, 3) RGB.  ``text`` -> tEXt chunks (latin-1)."""
    a = np.ascontiguousarray(img, dtype=np.uint8)
    if a.ndim == 2:
        h, w, ctype = a.shape[0], a.shape[1], 0
        rows = a
    elif a.ndim == 3 and a.shape[2] == 3:
        h, w, ctype = a.shape[0], a.shape[1], 2
        rows = a.reshape(h, w * 3)
    else:
        raise ValueError("expected (H, W) or (H, W, 3) uint8")
    raw = np.concatenate((np.zeros((h, 1), np.uint8), rows), axis=1).tobytes()
    out = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0))
    for k, v in (text or {}).items():
        out += _chunk(b"tEXt", str(k).encode("latin-1", "replace")[:79] + b"\x00" + str(v).encode("latin-1", "replace"))
    return out + _chunk(b"IDAT", zlib.compress(raw, 6)) + _chunk(b"IEND", b"")


def decode_png(data: bytes) -> np.ndarray:
    """Decode what ``encode_png`` writes (non-interlaced 8-bit gray/RGB, filter 0 only); used by the tests."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, idat, w = 8, b"", 0
    h = ctype = 0
    while pos < len(data):
        n, tag = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        if tag == b"IHDR":
            w, h, _, ctype = struct.unpack(">IIBB", body[:10])
        elif tag == b"IDAT":
            idat += body
        pos += 12 + n
    ch = 3 if ctype == 2 else 1
    raw = np.frombuffer(zlib.decompress(idat), np.uint8).reshape(h, 1 + w * ch)
    if np.any(raw[:, 0] != 0):
        raise ValueError("unsupported PNG filter")
    img = raw[:, 1:].reshape(h, w, ch)
    return img[:, :, 0] if ch == 1 else img
