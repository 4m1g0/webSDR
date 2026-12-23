"""Image assembly for Meteor-M MSU-MR LRPT channels (APID 64..69) and RGB compositing.

Each image packet (sequence counter ``seq``) holds 14 MCUs (112 px) of one 8-pixel-high stripe of one channel; a stripe
is 14 packets = 1568 px wide.  Packets of the active channels are interleaved in the sequence-number space, one
"slot" of 14 packets per channel, followed by one APID 70 (time) packet: with three channels a stripe repeats every
3*14+1 = 43 sequence numbers.  The row of a packet is derived from its sequence number (14 bit, unwrapped), the
position inside the stripe (``mcu_id``/14) and the channel slot, like artlav's ``meteor_decoder`` (met_jpg.pas,
GPL-3.0) does; missing packets therefore leave black gaps instead of shifting the image.

Payload layout of an image packet (after the 14 byte packet header): mcu_id(1) scan header(2) segment header(2)
quality(1) then the Huffman coded MCUs.
"""
from __future__ import annotations

from typing import Dict, Optional

import numpy as np

from .jpeg import MCU_PER_PACKET, decode_segment

MCU_PER_LINE = 196
WIDTH = MCU_PER_LINE * 8  # 1568
IMAGE_APIDS = (64, 65, 66, 67, 68, 69)
TIME_APID = 70
# default slot (in units of 14 packets) of each channel inside the stripe cycle (68 shares slot 2 with 66, as in
# the older M2 configuration that carried channels 1, 2 and 4)
DEFAULT_SLOTS = {64: 0, 65: 1, 66: 2, 67: 3, 68: 2, 69: 4}
SEQ_MOD = 16384


class ImageAssembler:
    def __init__(self, stride: Optional[int] = None, slots: Optional[dict] = None):
        self.slots = dict(DEFAULT_SLOTS if slots is None else slots)
        self.stride = stride
        self._fixed_stride = stride is not None
        self._imgs: Dict[int, np.ndarray] = {}
        self._rows = 0  # highest filled row + 8
        self._last_seq: Optional[int] = None
        self._wraps = 0
        self._base: Optional[int] = None
        self._pending = []  # packets buffered until the stripe stride is known
        self._first_key = None
        self._first_u = None
        self.packets = 0
        self.mcus = 0
        self.bad_packets = 0
        self.hdr_time_ms: Optional[int] = None

    # ---- public -------------------------------------------------------------------------------------------
    @property
    def lines(self) -> int:
        """Number of 8-pixel stripes covered so far (image height / 8)."""
        return self._rows // 8

    def add(self, apid: int, seq: int, data: bytes) -> None:
        if apid not in IMAGE_APIDS:
            return
        if len(data) < 7:
            self.bad_packets += 1
            return
        mcu_id = data[0]
        if mcu_id % MCU_PER_PACKET or mcu_id >= MCU_PER_LINE:
            self.bad_packets += 1
            return
        u = self._unwrap(seq)
        j = mcu_id // MCU_PER_PACKET
        if self.stride is None:
            if self._first_key is None:
                self._first_key = (apid, j)
                self._first_u = u
            elif (apid, j) == self._first_key and u > self._first_u:
                d = u - self._first_u
                self.stride = d if 15 <= d <= 14 * 6 + 1 else 43
                self._flush()
            else:
                pass
            if self.stride is None:
                self._pending.append((apid, u, j, data))
                if len(self._pending) > 14 * 6 * 3:  # never saw a repeat: fall back to the 3-channel layout
                    self.stride = 43
                    self._flush()
                return
        self._place(apid, u, j, data)

    def apids(self):
        return sorted(self._imgs) if self._rows else []

    def images(self) -> Dict[int, np.ndarray]:
        """Per APID uint8 arrays (height, 1568); all channels share the same height."""
        h = self._rows
        return {a: img[:h].copy() for a, img in sorted(self._imgs.items())}

    def composite(self, r: int, g: int, b: int, equalize: bool = True) -> np.ndarray:
        return composite(self.images(), r, g, b, equalize=equalize)

    # ---- internals ----------------------------------------------------------------------------------------
    def _unwrap(self, seq: int) -> int:
        if self._last_seq is not None:
            d = seq - self._last_seq
            if d < -SEQ_MOD // 2:
                self._wraps += 1
            elif d > SEQ_MOD // 2:  # late packet from before the wrap
                self._last_seq = seq
                return seq + (self._wraps - 1) * SEQ_MOD
        self._last_seq = seq
        return seq + self._wraps * SEQ_MOD

    def _flush(self):
        pend, self._pending = self._pending, []
        for apid, u, j, data in pend:
            self._place(apid, u, j, data)

    def _slot(self, apid: int) -> int:
        return self.slots.get(apid, apid - 64)

    def _place(self, apid: int, u: int, j: int, data: bytes) -> None:
        start = u - j - MCU_PER_PACKET * self._slot(apid)
        if self._base is None:
            self._base = start
        row = int(round((start - self._base) / self.stride))
        if row < 0:
            return
        y = row * 8
        mcu_id = data[0]
        q = data[5]
        pix, err = decode_segment(bytes(data[6:]), q)
        self.packets += 1
        if err:
            self.bad_packets += 1
        m = len(pix)
        if m == 0:
            return
        img = self._imgs.get(apid)
        if img is None or y + 8 > img.shape[0]:
            new_h = max(y + 8 + 128, 256 if img is None else img.shape[0] * 2)
            new = np.zeros((new_h, WIDTH), dtype=np.uint8)
            if img is not None:
                new[:img.shape[0]] = img
            for a, im in list(self._imgs.items()):  # keep all channels the same capacity
                if a != apid and im.shape[0] < new_h:
                    g = np.zeros((new_h, WIDTH), dtype=np.uint8)
                    g[:im.shape[0]] = im
                    self._imgs[a] = g
            self._imgs[apid] = img = new
        for a, im in list(self._imgs.items()):
            if im.shape[0] < img.shape[0]:
                g = np.zeros((img.shape[0], WIDTH), dtype=np.uint8)
                g[:im.shape[0]] = im
                self._imgs[a] = g
        x0 = mcu_id * 8
        img[y:y + 8, x0:x0 + m * 8] = pix.transpose(1, 0, 2).reshape(8, m * 8)
        self.mcus += m
        if y + 8 > self._rows:
            self._rows = y + 8


def equalize(img: np.ndarray, valid: Optional[np.ndarray] = None) -> np.ndarray:
    """Histogram equalisation of a uint8 image, ignoring ``valid == False`` pixels (default: all non-zero rows)."""
    img = np.asarray(img, dtype=np.uint8)
    if valid is None:
        valid = img > 0
    vals = img[valid]
    if vals.size < 16:
        return img.copy()
    hist = np.bincount(vals, minlength=256).astype(np.float64)
    cdf = np.cumsum(hist)
    cdf = (cdf - cdf[0]) / max(cdf[-1] - cdf[0], 1.0)
    lut = np.clip(np.rint(cdf * 255.0), 0, 255).astype(np.uint8)
    out = lut[img]
    out[~valid] = 0
    return out


def stretch(img: np.ndarray, lo_pct: float = 1.0, hi_pct: float = 99.0) -> np.ndarray:
    """Linear percentile contrast stretch (non-zero pixels)."""
    img = np.asarray(img, dtype=np.uint8)
    vals = img[img > 0]
    if vals.size < 16:
        return img.copy()
    lo, hi = np.percentile(vals, [lo_pct, hi_pct])
    if hi <= lo:
        return img.copy()
    out = np.clip((img.astype(np.float32) - lo) * 255.0 / (hi - lo), 0, 255).astype(np.uint8)
    out[img == 0] = 0
    return out


def composite(images: Dict[int, np.ndarray], r: int, g: int, b: int, equalize_channels: bool = True,
              equalize: Optional[bool] = None) -> np.ndarray:
    """Stack three channels (APIDs) into an RGB uint8 image (H, W, 3).  Missing channels are black."""
    if equalize is not None:
        equalize_channels = equalize
    chans = [images.get(a) for a in (r, g, b)]
    ref = next((c for c in chans if c is not None), None)
    if ref is None:
        return np.zeros((0, WIDTH, 3), dtype=np.uint8)
    h = min(c.shape[0] for c in chans if c is not None)
    planes = []
    for c in chans:
        if c is None:
            planes.append(np.zeros((h, WIDTH), dtype=np.uint8))
        else:
            c = c[:h]
            planes.append(equalize_fn(c) if equalize_channels else c)
    return np.stack(planes, axis=2)


equalize_fn = equalize
