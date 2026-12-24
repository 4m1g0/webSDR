"""Two-dimensional bit buffer, ported from rtl_433 src/bitbuffer.c and include/bitbuffer.h.

Ported from rtl_433 (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark.

The storage mirrors the C structure so that decoders can be ported line by line:

* ``bb.num_rows``                number of active rows
* ``bb.bits_per_row[row]``       number of valid bits of a row (list of ``BITBUF_ROWS`` ints)
* ``bb.syncs_before_row[row]``   number of sync pulses before the row
* ``bb.bb[row]``                 the row bytes, MSB first, as a *mutable* ``memoryview`` that starts at the row and runs to
                                 the end of the buffer (like the C pointer, a row longer than ``BITBUF_COLS * 8`` bits
                                 spills over into the following physical rows). ``bb.bb[row][i]`` is a byte 0..255.
                                 Writing is allowed (``b[0] = ~b[0] & 0xff``), but remember that Python integers do not wrap:
                                 mask results with ``& 0xff`` where C would use a ``uint8_t``.

The geometry is the default one of rtl_433: 50 physical rows of 128 bytes.
"""
from __future__ import annotations

import ctypes

from websdr import native

from .constants import BITBUF_COLS, BITBUF_ROWS, BITBUF_MAX_ROW_BITS, UINT16_MAX

__all__ = ["BitBuffer", "bitrow_get_bit", "bitrow_get_byte", "bitrow_hex", "bitrow_code"]

_ZERO = bytes(BITBUF_ROWS * BITBUF_COLS)
_ROW_BYTES = BITBUF_COLS
_NO_BITS = [0] * BITBUF_ROWS


def bitrow_get_bit(bitrow, bit_idx: int) -> int:
    """Return a single bit of a bit row (``bitrow_get_bit``)."""
    return (bitrow[bit_idx >> 3] >> (7 - (bit_idx & 7))) & 1


def bitrow_get_byte(bitrow, bit_idx: int) -> int:
    """Return a byte from a bit row at ``bit_idx`` (may be unaligned) (``bitrow_get_byte``)."""
    i = bit_idx >> 3
    s = bit_idx & 7
    nxt = bitrow[i + 1] if i + 1 < len(bitrow) else 0
    return ((bitrow[i] << s) | (nxt >> (8 - s))) & 0xFF


def bitrow_hex(bitrow, bit_len: int) -> str:
    """Hex string of the bytes of a row (``bitrow_snprint``): ``(bit_len + 7) // 8`` bytes, 2 hex digits each."""
    return bytes(bitrow[: (bit_len + 7) // 8]).hex()


def bitrow_code(bitrow, bit_len: int) -> str:
    """The ``{nnn}hex`` representation of a row as printed by rtl_433 (``bitrow_asprint_code``).

    The last nibble is dropped if the length is not a whole number of bytes and the row has at most 4 bits of it."""
    s = "{%d}" % bit_len
    hexs = bytes(bitrow[: (bit_len + 7) // 8]).hex()
    hexs = hexs[: (bit_len + 3) // 4]
    if bit_len == 0:
        hexs = "0"
    return s + hexs


class _Rows:
    """``bb.bb[row]`` accessor returning a writable memoryview that spans to the end of the buffer."""

    __slots__ = ("_flat", "_mv")

    def __init__(self, flat: bytearray) -> None:
        self._flat = flat
        self._mv = memoryview(flat)

    def __getitem__(self, row: int):
        if row < 0 or row >= BITBUF_ROWS:
            raise IndexError("bitbuffer row %d out of range" % row)
        return self._mv[row * _ROW_BYTES:]

    def __len__(self) -> int:
        return BITBUF_ROWS


class BitBuffer:
    """A two-dimensional bit buffer (``bitbuffer_t``). All methods mirror the ``bitbuffer_*`` C functions."""

    __slots__ = ("num_rows", "free_row", "bits_per_row", "syncs_before_row", "_flat", "bb", "address")

    def __init__(self) -> None:
        self.num_rows = 0
        self.free_row = 0
        self.bits_per_row = [0] * BITBUF_ROWS
        self.syncs_before_row = [0] * BITBUF_ROWS
        self._flat = bytearray(_ZERO)
        self.bb = _Rows(self._flat)
        self.address = ctypes.addressof(ctypes.c_char.from_buffer(self._flat))   # it never moves: ``bb`` holds a view of it

    # ------------------------------------------------------------------------------------------------ construction
    @classmethod
    def from_code(cls, code: str) -> "BitBuffer":
        """Build a buffer from a ``bitbuffer_parse`` string such as ``"{24}a9878c/{8}ff"`` (hex, rows separated by ``/``
        or prefixed with a ``{bit count}``)."""
        bb = cls()
        bb.parse(code)
        return bb

    @classmethod
    def from_rows(cls, rows) -> "BitBuffer":
        """Build a buffer from rows given as ``(bytes, bit_len)`` tuples, ``bytes`` (whole bytes), or '0'/'1' strings."""
        bb = cls()
        first = True
        for row in rows:
            if not first:
                bb.add_row()
            first = False
            if isinstance(row, str):
                for ch in row:
                    if ch in "01":
                        bb.add_bit(int(ch))
            else:
                data, nbits = (row, len(row) * 8) if isinstance(row, (bytes, bytearray)) else row
                for i in range(nbits):
                    bb.add_bit((data[i >> 3] >> (7 - (i & 7))) & 1)
        return bb

    def clear(self) -> None:
        """Clear the content (``bitbuffer_clear``)."""
        self.num_rows = 0
        self.free_row = 0
        self.bits_per_row[:] = _NO_BITS
        self.syncs_before_row[:] = _NO_BITS
        self._flat[:] = _ZERO

    def copy(self) -> "BitBuffer":
        c = BitBuffer()
        c.num_rows = self.num_rows
        c.free_row = self.free_row
        c.bits_per_row = list(self.bits_per_row)
        c.syncs_before_row = list(self.syncs_before_row)
        c._flat[:] = self._flat
        return c

    # --------------------------------------------------------------------------------------------------- adding
    def add_bit(self, bit: int) -> None:
        """Add a single bit at the end of the buffer, MSB first (``bitbuffer_add_bit``)."""
        if self.num_rows == 0:
            self.free_row = self.num_rows = 1  # add first row automatically
        r = self.num_rows - 1
        n = self.bits_per_row[r]
        if n == UINT16_MAX:
            return
        if n > 0 and n % (BITBUF_COLS * 8) == 0:
            # spill into next row
            if self.free_row < BITBUF_ROWS:
                self.free_row += 1
            else:
                return
        idx = r * _ROW_BYTES + (n >> 3)
        if idx < len(self._flat):
            self._flat[idx] |= (bit << (7 - (n & 7))) & 0xFF
            self.bits_per_row[r] = n + 1

    def _set_width(self, width: int) -> None:
        """Set the width of the current (last) row by expanding or truncating as needed (``bitbuffer_set_width``)."""
        if self.num_rows == 0:
            self.free_row = self.num_rows = 1
        remaining_rows = BITBUF_ROWS - self.num_rows + 1
        remaining_bits = remaining_rows * BITBUF_COLS * 8
        if width > remaining_bits:
            width = remaining_bits
        r = self.num_rows - 1
        cur = self.bits_per_row[r]
        base = r * _ROW_BYTES
        if cur > width:
            clr_from = (width + 7) // 8
            clr_end = (cur + 7) // 8
            for i in range(clr_from, clr_end):
                self._flat[base + i] = 0
            if base + width // 8 < len(self._flat):
                self._flat[base + width // 8] &= (0xFF00 >> (width % 8)) & 0xFF
        self.bits_per_row[r] = width
        extra_rows = 0 if width == 0 else (width - 1) // (BITBUF_COLS * 8)
        self.free_row = self.num_rows + extra_rows

    def add_row(self) -> None:
        """Add a new row (``bitbuffer_add_row``)."""
        if self.num_rows == 0:
            self.free_row = self.num_rows = 1
        if self.free_row < BITBUF_ROWS:
            self.free_row += 1
            self.num_rows = self.free_row
        else:
            self.bits_per_row[self.num_rows - 1] = 0  # clear last row to handle overflow somewhat gracefully

    def add_sync(self) -> None:
        """Increment the sync counter, add a new row if the current one is not empty (``bitbuffer_add_sync``)."""
        if self.num_rows == 0:
            self.free_row = self.num_rows = 1
        if self.bits_per_row[self.num_rows - 1]:
            self.add_row()
        self.syncs_before_row[self.num_rows - 1] += 1

    # ------------------------------------------------------------------------------------------ whole-buffer ops
    def invert(self) -> None:
        """Invert all bits (the unused bits of the last byte stay zero) (``bitbuffer_invert``)."""
        for row in range(self.num_rows):
            n = self.bits_per_row[row]
            if n > 0:
                b = self.bb[row]
                last_col = (n - 1) // 8
                last_bits = ((n - 1) % 8) + 1
                for col in range(last_col + 1):
                    b[col] = (~b[col]) & 0xFF
                b[last_col] ^= 0xFF >> last_bits

    def nrzs_decode(self) -> None:
        """NRZ-S (space) decode: 1 = no level change, 0 = level change (``bitbuffer_nrzs_decode``)."""
        for row in range(self.num_rows):
            n = self.bits_per_row[row]
            if n > 0:
                b = self.bb[row]
                last_col = (n - 1) // 8
                last_bits = ((n - 1) % 8) + 1
                prev = 0
                for col in range(last_col + 1):
                    mask = (prev << 7) | (b[col] >> 1)
                    prev = b[col]
                    b[col] = (b[col] ^ ~mask) & 0xFF
                b[last_col] &= (0xFF << (8 - last_bits)) & 0xFF

    def nrzm_decode(self) -> None:
        """NRZ-M (mark) decode: 1 = level change, 0 = no change (``bitbuffer_nrzm_decode``)."""
        for row in range(self.num_rows):
            n = self.bits_per_row[row]
            if n > 0:
                b = self.bb[row]
                last_col = (n - 1) // 8
                last_bits = ((n - 1) % 8) + 1
                prev = 0
                for col in range(last_col + 1):
                    mask = (prev << 7) | (b[col] >> 1)
                    prev = b[col]
                    b[col] = (b[col] ^ mask) & 0xFF
                b[last_col] &= (0xFF << (8 - last_bits)) & 0xFF

    # ------------------------------------------------------------------------------------------------ extraction
    def _byte(self, row: int, idx: int) -> int:
        i = row * _ROW_BYTES + idx
        return self._flat[i] if i < len(self._flat) else 0

    def extract_bytes(self, row: int, pos: int, out, length: int) -> int:
        """Extract (potentially unaligned) bits into the byte array ``out``; ``length`` is in bits
        (``bitbuffer_extract_bytes``). Returns the number of bits extracted (0 on out of range). ``out`` must be a
        writable bytearray of at least ``(length + 7) // 8`` bytes."""
        if length == 0 or row >= self.num_rows:
            return 0
        bits_len = self.bits_per_row[row]
        bits_avail = bits_len - pos if pos <= bits_len else 0
        len_avail = length if length <= bits_avail else bits_avail
        if len_avail == 0:
            return 0
        nbytes = (len_avail + 7) // 8
        if (pos & 7) == 0:
            for i in range(nbytes):
                out[i] = self._byte(row, (pos >> 3) + i)
        else:
            shift = 8 - (pos & 7)
            p = pos >> 3
            word = self._byte(row, p)
            for i in range(nbytes):
                word = ((word << 8) & 0xFFFF) | self._byte(row, p + 1)
                p += 1
                out[i] = (word >> shift) & 0xFF
        if len_avail & 7:
            out[(len_avail - 1) // 8] &= (0xFF00 >> (len_avail & 7)) & 0xFF
        return len_avail

    def get_bytes(self, row: int, pos: int, length: int) -> bytearray:
        """Pythonic ``extract_bytes``: returns the extracted bytes (possibly fewer bits than requested)."""
        out = bytearray((length + 7) // 8 + 1)
        n = self.extract_bytes(row, pos, out, length)
        return out[: (n + 7) // 8]

    def row_bytes(self, row: int) -> bytes:
        """The bytes of a row, ``(bits + 7) // 8`` of them."""
        return bytes(self.bb[row][: (self.bits_per_row[row] + 7) // 8])

    def get_bit(self, row: int, idx: int) -> int:
        return (self._byte(row, idx >> 3) >> (7 - (idx & 7))) & 1

    # --------------------------------------------------------------------------------------------------- search
    def search(self, row: int, start: int, pattern, pattern_bits_len: int) -> int:
        """Search a row from bit ``start`` for ``pattern`` (bytes, MSB first, e.g. ``b"\\xac"`` for 011011 ...).
        Returns the bit position of the first match or the row length if not found (``bitbuffer_search``)."""
        n = self.bits_per_row[row]
        lib = native.get("ism")
        if lib and start >= 0:
            i = row * _ROW_BYTES
            return lib.ism_search(self.address + i, len(self._flat) - i, n, start, bytes(pattern), pattern_bits_len)
        ipos = start
        ppos = 0
        while ipos < n and ppos < pattern_bits_len:
            if self.get_bit(row, ipos) == ((pattern[ppos >> 3] >> (7 - (ppos & 7))) & 1):
                ppos += 1
                ipos += 1
                if ppos == pattern_bits_len:
                    return ipos - pattern_bits_len
            else:
                ipos -= ppos
                ipos += 1
                ppos = 0
        return n

    # ----------------------------------------------------------------------------------------------- Manchester
    def manchester_decode(self, row: int, start: int, outbuf: "BitBuffer", maxbits: int) -> int:
        """IEEE 802.3 Manchester decode (high-low = 0, low-high = 1) of a row into ``outbuf``; decodes at most
        ``maxbits`` data bits (0 = all). Returns the position in the input row (``bitbuffer_manchester_decode``)."""
        n = self.bits_per_row[row]
        ipos = start
        if maxbits and n > start + maxbits * 2:
            n = start + maxbits * 2
        while ipos < n:
            bit1 = self.get_bit(row, ipos)
            ipos += 1
            bit2 = self.get_bit(row, ipos)
            ipos += 1
            if bit1 == bit2:
                break
            outbuf.add_bit(bit2)
        return ipos

    def differential_manchester_decode(self, row: int, start: int, outbuf: "BitBuffer", maxbits: int) -> int:
        """Differential Manchester decode of a row into ``outbuf`` (``bitbuffer_differential_manchester_decode``)."""
        n = self.bits_per_row[row]
        ipos = start
        bit2 = 0
        if maxbits and n > start + maxbits * 2:
            n = start + maxbits * 2
        # the first long pulse will determine the clock, if needed skip one short pulse to get in sync
        while ipos < n:
            bit1 = self.get_bit(row, ipos)
            ipos += 1
            bit2 = self.get_bit(row, ipos)
            ipos += 1
            bit3 = self.get_bit(row, ipos)
            if bit1 != bit2:
                if bit2 != bit3:
                    outbuf.add_bit(0)
                else:
                    bit2 = bit1
                    ipos -= 1
                    break
            else:
                bit2 = 1 - bit1
                ipos -= 2
                break
        while ipos < n:
            bit1 = self.get_bit(row, ipos)
            ipos += 1
            if bit1 == bit2:
                break  # clock missing, abort
            bit2 = self.get_bit(row, ipos)
            ipos += 1
            outbuf.add_bit(1 if bit1 == bit2 else 0)
        return ipos

    # ------------------------------------------------------------------------------------------------- repeats
    def compare_rows(self, row_a: int, row_b: int, max_bits: int = 0) -> bool:
        """Compare two rows; if ``max_bits`` > 0 only that many bits are compared (``bitbuffer_compare_rows``)."""
        bpr = self.bits_per_row
        if max_bits == 0 or bpr[row_a] < max_bits or bpr[row_b] < max_bits:
            if bpr[row_a] != bpr[row_b]:
                return False
            nb = (bpr[row_a] + 7) // 8
            ia, ib = row_a * _ROW_BYTES, row_b * _ROW_BYTES
            return self._flat[ia:ia + nb] == self._flat[ib:ib + nb]
        last = (max_bits - 1) // 8
        mask = 0xFF00 >> (max_bits & 7)
        ia, ib = row_a * _ROW_BYTES, row_b * _ROW_BYTES
        nb = max_bits // 8
        return (self._flat[ia:ia + nb] == self._flat[ib:ib + nb]
                and (self._flat[ia + last] & mask) == (self._flat[ib + last] & mask))

    def count_repeats(self, row: int, max_bits: int = 0) -> int:
        """Count how often ``row`` occurs (including itself) (``bitbuffer_count_repeats``)."""
        cnt = 0
        for i in range(self.num_rows):
            if self.compare_rows(row, i, max_bits):
                cnt += 1
        return cnt

    def find_repeated_row(self, min_repeats: int, min_bits: int) -> int:
        """Index of the first row with at least ``min_bits`` bits that occurs at least ``min_repeats`` times
        (all bits must match), or -1 (``bitbuffer_find_repeated_row``)."""
        for i in range(self.num_rows):
            if self.bits_per_row[i] >= min_bits and self.count_repeats(i, 0) >= min_repeats:
                return i
        return -1

    def find_repeated_prefix(self, min_repeats: int, min_bits: int) -> int:
        """Like ``find_repeated_row`` but only a ``min_bits`` long prefix is compared (``bitbuffer_find_repeated_prefix``)."""
        for i in range(self.num_rows):
            if self.bits_per_row[i] >= min_bits and self.count_repeats(i, min_bits) >= min_repeats:
                return i
        return -1

    # --------------------------------------------------------------------------------------------------- parse
    def parse(self, code: str) -> None:
        """Parse a hex code string into the buffer (``bitbuffer_parse``): optional ``0x`` prefixes, rows separated by
        ``/`` or prefixed by ``{bit_count}``, whitespace ignored."""
        self.clear()
        data = 0
        width = -1
        i = 0
        n = len(code)
        while i < n:
            c = code[i]
            if c == " ":
                i += 1
                continue
            if c == "0" and i + 1 < n and code[i + 1] in "xX":
                i += 2
                continue
            if c == "{":
                if width >= 0:
                    self._set_width(width)
                if self.num_rows > 0:
                    self.add_row()
                j = i + 1
                k = j
                while k < n and (code[k].isalnum() or code[k] in "+-"):
                    k += 1
                try:
                    width = int(code[j:k], 0)
                except ValueError:
                    width = 0
                i = k
                while i < n and code[i] in " \t\r\n":
                    i += 1
                if width > BITBUF_MAX_ROW_BITS:
                    width = BITBUF_MAX_ROW_BITS
                if i >= n:
                    break
                i += 1  # the closing brace
                continue
            if c == "/":
                if width >= 0:
                    self._set_width(width)
                    width = -1
                self.add_row()
                i += 1
                continue
            if "0" <= c <= "9":
                data = ord(c) - 48
            elif "A" <= c <= "F":
                data = ord(c) - 55
            elif "a" <= c <= "f":
                data = ord(c) - 87
            self.add_bit((data >> 3) & 1)
            self.add_bit((data >> 2) & 1)
            self.add_bit((data >> 1) & 1)
            self.add_bit(data & 1)
            i += 1
        if width >= 0:
            self._set_width(width)

    # ----------------------------------------------------------------------------------------------- printing
    def row_code(self, row: int) -> str:
        return bitrow_code(self.bb[row], self.bits_per_row[row])

    def codes(self) -> list[str]:
        """``["{nn}hex", ...]`` for every row, like the ``codes`` array of rtl_433's verbose output."""
        return [self.row_code(r) for r in range(self.num_rows)]

    def __repr__(self) -> str:
        return "BitBuffer(%s)" % "/".join(self.codes())

    def to_bits(self, row: int) -> str:
        """The row as a string of '0'/'1'."""
        return "".join(str(self.get_bit(row, i)) for i in range(self.bits_per_row[row]))
