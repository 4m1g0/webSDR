"""Storage of the FM rewind buffer: cu8 IQ ring, time index, spectrogram history and the ``Recording`` that ties them.

* ``IqRing``      -- circular buffer of interleaved unsigned 8 bit IQ (rtl_sdr "cu8", 2 bytes per complex sample) addressed by an
                     absolute, ever growing *sample counter*.  One writer thread, any number of readers.  Readers never take a
                     lock: they copy a slice, then ask the ring how much of it was overwritten while they copied (the writer
                     publishes the end of the block it is about to write *before* touching the data, so a reader can tell).
                     The buffer lives in RAM or in a sparse memory-mapped file (``~/.cache/websdr/fm/``).
* ``TimeIndex``   -- sample counter <-> wall clock.  Time is piecewise linear: a new segment starts whenever the wall clock jumped
                     ahead of the sample clock (dropped reads, receiver paused and resumed); the lost seconds are kept in ``gaps``.
* ``SpecHistory`` -- one spectrum row (float16 dB, ``nbins`` bins) per ``row_samples`` samples, stored alongside the IQ so that
                     scrolling back is a copy, not a re-FFT.  Row ``r`` covers samples ``[r*row_samples, (r+1)*row_samples)``.
* ``Recording``   -- the three together plus the event detector; ``feed()`` is the only entry point of the capture thread.
"""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path

import numpy as np

from ...dsp import iq_from_u8
from .dsp import NBINS, SpectrumAnalyzer

CACHE_DIR = Path.home() / ".cache" / "websdr" / "fm"
RAM_MAX_BYTES = 256 * 1024 * 1024          # "auto" storage uses RAM up to this size, a file above it
DISK_MARGIN = 256 * 1024 * 1024            # free space that must remain after the ring file is (fully) written
GAP_S = 1.0                                # wall clock ahead of the sample clock by more than this = a gap in the recording
REANCHOR_S = 0.25                          # ... by more than this (clock drift, a slow consumer): silently re-anchor the time index
ROW_S = 0.05                               # one spectrum row per 50 ms (20 rows/s)
BYTES_PER_SAMPLE = 2


class StorageError(RuntimeError):
    pass


# ------------------------------------------------------------------------------------------------------ storage planning
def free_disk_bytes(path: Path) -> int:
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


def available_ram_bytes() -> int:
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 1 << 62                                           # unknown (non-Linux): do not block


def plan_storage(nbytes: int, mode: str = "auto", cache_dir: Path | str | None = None) -> tuple[str, Path | None]:
    """Decide where a ring of ``nbytes`` lives: returns ("ram", None) or ("disk", directory).  Raises StorageError."""
    if mode not in ("auto", "ram", "disk"):
        raise ValueError("storage must be 'auto', 'ram' or 'disk'")
    if mode == "auto":
        mode = "ram" if nbytes <= RAM_MAX_BYTES else "disk"
    if mode == "ram":
        if nbytes > available_ram_bytes() - (512 << 20):
            raise StorageError(f"not enough free RAM for a {nbytes / 1e6:.0f} MB ring: use storage='disk' or fewer minutes")
        return "ram", None
    d = Path(cache_dir) if cache_dir else CACHE_DIR
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise StorageError(f"cannot create {d}: {e}") from e
    free = free_disk_bytes(d)
    if free < nbytes + DISK_MARGIN:
        raise StorageError(f"not enough disk space in {d}: the ring needs {nbytes / 1e6:.0f} MB (+{DISK_MARGIN >> 20} MB margin), "
                           f"{free / 1e6:.0f} MB are free; use fewer minutes or a lower sample rate")
    return "disk", d


def cleanup_stale(cache_dir: Path | str | None = None) -> int:
    """Delete ring files left behind by processes that no longer exist (name: ``fm-<pid>-<id>.*``). Returns the count."""
    d = Path(cache_dir) if cache_dir else CACHE_DIR
    n = 0
    if not d.is_dir():
        return 0
    for f in d.glob("fm-*-*"):
        try:
            pid = int(f.name.split("-")[1])
        except (IndexError, ValueError):
            continue
        if pid == os.getpid():
            continue
        try:
            os.kill(pid, 0)
            continue                                         # alive
        except ProcessLookupError:
            pass
        except PermissionError:
            continue
        try:
            f.unlink()
            n += 1
        except OSError:
            pass
    return n


class _Block:
    """A byte array in RAM or in a sparse memory-mapped file that is removed on ``close``."""

    def __init__(self, nbytes: int, directory: Path | None, tag: str) -> None:
        self.path: Path | None = None
        if directory is None:
            self.arr = np.zeros(nbytes, dtype=np.uint8)
        else:
            self.path = Path(directory) / f"fm-{os.getpid()}-{tag}"
            with open(self.path, "wb") as f:
                f.truncate(nbytes)                           # sparse: blocks are allocated as they are written
            self.arr = np.memmap(self.path, mode="r+", dtype=np.uint8, shape=(nbytes,))
        _LIVE.add(self)

    def close(self) -> None:
        """Drop the buffer and delete the file.  The mapping itself is released when the last numpy view of it goes away
        (a late write by a thread that still holds a reference lands in memory that is no longer backed by a file, never in
        an unmapped page)."""
        _LIVE.discard(self)
        self.arr = np.zeros(0, dtype=np.uint8)
        if self.path is not None:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.path = None


_LIVE: set = set()


@atexit.register
def _close_all() -> None:                                    # files are deleted on exit even if nobody called close()
    for b in list(_LIVE):
        b.close()


# ------------------------------------------------------------------------------------------------------ IQ ring
class IqRing:
    """Circular cu8 buffer.  ``total`` = samples ever written (the sample counter); the newest ``capacity`` samples are readable."""

    def __init__(self, capacity: int, directory: Path | None = None, tag: str | None = None) -> None:
        if capacity < 1024:
            raise ValueError("ring too small")
        self.capacity = int(capacity)
        self._blk = _Block(2 * self.capacity, directory, tag or uuid.uuid4().hex[:8] + ".iq")
        self.buf = self._blk.arr
        self.total = 0                  # published after the data is in place
        self._wend = 0                  # end of the block being written (published before the data is touched)
        self.mode = "ram" if directory is None else "disk"
        self.path = self._blk.path
        self.closed = False

    @property
    def oldest(self) -> int:
        """First sample that is still safe to read."""
        return max(0, max(self.total, self._wend) - self.capacity)

    def write(self, u8: np.ndarray) -> int:
        """Append interleaved I,Q bytes (even length).  Single writer.  Returns the new ``total``."""
        if self.closed:
            return self.total
        n2 = len(u8)
        if n2 & 1:
            raise ValueError("cu8 data must hold whole I/Q pairs")
        n = n2 // 2
        cap = self.capacity
        start = self.total
        if n > cap:                                          # more than the ring holds: only the newest samples survive
            u8, n2 = u8[-2 * cap:], 2 * cap
            start, n = start + (n - cap), cap
            end = start + n
        else:
            end = start + n
        self._wend = end                                     # tell readers these samples are about to be replaced
        pos = (start % cap) * 2
        first = min(n2, 2 * cap - pos)
        self.buf[pos:pos + first] = u8[:first]
        if first < n2:
            self.buf[:n2 - first] = u8[first:]
        self.total = end
        return self.total

    def read(self, start: int, n: int) -> tuple[int, np.ndarray]:
        """Copy ``n`` samples from ``start`` -> (first sample actually returned, uint8 array of 2*m bytes).

        The result is clipped to what exists (``[oldest, total)``) and to what was not overwritten while copying, so it may
        be shorter than asked and may start later than ``start``; it never contains data of a different sample."""
        if self.closed:
            return 0, np.zeros(0, dtype=np.uint8)
        start = int(start)
        end = min(start + int(n), self.total)
        start = max(start, self.oldest)
        if end <= start:
            return max(start, 0), np.zeros(0, dtype=np.uint8)
        cap = self.capacity
        pos = (start % cap) * 2
        n2 = 2 * (end - start)
        first = min(n2, 2 * cap - pos)
        out = np.empty(n2, dtype=np.uint8)
        out[:first] = self.buf[pos:pos + first]
        if first < n2:
            out[first:] = self.buf[:n2 - first]
        valid_from = max(self.total, self._wend) - cap       # everything older than this may have been replaced meanwhile
        if valid_from > start:
            cut = min(valid_from, end) - start
            return start + cut, out[2 * cut:]
        return start, out

    def close(self) -> None:
        self.closed = True                  # ``buf`` keeps pointing at the old mapping so a late write cannot fault
        self._blk.close()


# ------------------------------------------------------------------------------------------------------ time index
class TimeIndex:
    """Sample counter <-> wall clock (seconds since the epoch), piecewise linear, thread safe."""

    def __init__(self, sample_rate: float) -> None:
        self.fs = float(sample_rate)
        self._lock = threading.Lock()
        self._seg: list[tuple[int, float]] = []             # (first sample, wall time of it), increasing in both
        self.gaps: list[dict] = []                          # {"sample", "lost_s", "wall"} (newest last)
        self._end_sample = 0
        self._end_wall = 0.0

    def add_block(self, first_sample: int, n: int, wall_end: float) -> float:
        """Register a block ending (in wall time) at ``wall_end``.  Returns the lost seconds (0 unless a gap was detected)."""
        wall_start = wall_end - n / self.fs
        lost = 0.0
        with self._lock:
            if not self._seg:
                self._seg.append((first_sample, wall_start))
            else:
                expect = self._end_wall + (first_sample - self._end_sample) / self.fs
                behind = wall_start - expect
                if behind > GAP_S:
                    lost = behind
                    self._seg.append((first_sample, wall_start))
                    self.gaps.append({"sample": int(first_sample), "lost_s": round(lost, 3), "wall": wall_start})
                elif behind > REANCHOR_S:                    # the sample clock runs slower than the wall clock: follow it
                    self._seg.append((first_sample, wall_start))
            self._end_sample = first_sample + n
            self._end_wall = (self._seg[-1][1] + (self._end_sample - self._seg[-1][0]) / self.fs)
        return lost

    def mark_gap(self, sample: int, wall: float, lost_s: float) -> None:
        """Explicit discontinuity (receiver stopped and resumed): the next block starts a new segment at ``wall``."""
        with self._lock:
            self.gaps.append({"sample": int(sample), "lost_s": round(float(lost_s), 3), "wall": float(wall)})
            self._seg.append((int(sample), float(wall)))
            self._end_sample, self._end_wall = int(sample), float(wall)

    def time_of(self, sample: float) -> float:
        with self._lock:
            seg = self._seg
            if not seg:
                return 0.0
            i = max(0, int(np.searchsorted([s for s, _ in seg], sample, side="right")) - 1)
            s0, w0 = seg[i]
        return w0 + (sample - s0) / self.fs

    def sample_at(self, wall: float) -> float:
        """Sample whose wall time is ``wall`` (inside a gap: the first sample after it)."""
        with self._lock:
            seg = list(self._seg)
        if not seg:
            return 0.0
        walls = [w for _, w in seg]
        i = max(0, int(np.searchsorted(walls, wall, side="right")) - 1)
        s0, w0 = seg[i]
        s = s0 + (wall - w0) * self.fs
        if i + 1 < len(seg):
            s = min(s, seg[i + 1][0])
        return s

    def trim(self, oldest_sample: int) -> None:
        """Forget segments and gaps that end before ``oldest_sample`` (keep the segment that contains it)."""
        with self._lock:
            while len(self._seg) > 1 and self._seg[1][0] <= oldest_sample:
                self._seg.pop(0)
            self.gaps = [g for g in self.gaps if g["sample"] >= oldest_sample]

    def gaps_between(self, s0: int, s1: int) -> list[dict]:
        with self._lock:
            return [dict(g) for g in self.gaps if s0 <= g["sample"] < s1]


# ------------------------------------------------------------------------------------------------------ spectrum history
class SpecHistory:
    """Ring of spectrum rows (float16 dB)."""

    def __init__(self, rows: int, nbins: int, directory: Path | None = None, tag: str | None = None) -> None:
        self.rows, self.nbins = int(rows), int(nbins)
        self._blk = _Block(self.rows * self.nbins * 2, directory, tag or uuid.uuid4().hex[:8] + ".spec")
        self.arr = self._blk.arr.view(np.float16).reshape(self.rows, self.nbins)
        self.head = 0                      # rows written (row counter); row r lives at r % rows

    @property
    def oldest(self) -> int:
        return max(0, self.head - self.rows)

    def put(self, row: int, db: np.ndarray) -> None:
        self.arr[row % self.rows] = db
        self.head = max(self.head, row + 1)

    def get(self, r0: int, r1: int, step: int = 1) -> tuple[int, np.ndarray]:
        """Rows ``[r0, r1)`` clipped to what exists, reduced by ``step`` (max over each group, so short bursts survive).
        Returns (first row, float16 array [n, nbins])."""
        r0, r1 = max(int(r0), self.oldest), min(int(r1), self.head)
        step = max(1, int(step))
        if r1 <= r0:
            return r0, np.zeros((0, self.nbins), dtype=np.float16)
        idx = np.arange(r0, r1)
        data = self.arr[idx % self.rows]
        if step > 1:
            n = len(idx) // step * step
            tail = data[n:]
            head = data[:n].reshape(-1, step, self.nbins).max(axis=1) if n else np.zeros((0, self.nbins), np.float16)
            data = np.concatenate([head, tail.max(axis=0, keepdims=True)]) if len(tail) else head
        return r0, data

    def close(self) -> None:
        self._blk.close()


# ------------------------------------------------------------------------------------------------------ recording
def u8_to_complex(u8: np.ndarray) -> np.ndarray:
    """Interleaved cu8 -> complex64 in [-1, 1] (same scaling as ``RtlTcpDevice.read``)."""
    return iq_from_u8(u8)


def complex_to_u8(iq: np.ndarray) -> np.ndarray:
    x = np.ascontiguousarray(iq, dtype=np.complex64).view(np.float32) * np.float32(127.5)
    x += np.float32(127.5)
    np.rint(x, out=x)
    np.clip(x, 0, 255, out=x)
    return x.astype(np.uint8)


class Recording:
    """One capture session: fixed centre frequency and sample rate, ``minutes`` of IQ and spectrogram history."""

    def __init__(self, center_hz: float, sample_rate: int, minutes: float = 5.0, storage: str = "auto",
                 cache_dir: Path | str | None = None, row_s: float = ROW_S, nbins: int = NBINS, row_segments: int = 128) -> None:
        self.id = uuid.uuid4().hex[:8]
        self.center_hz, self.fs = float(center_hz), int(sample_rate)
        self.minutes = float(minutes)
        if not 0.05 <= self.minutes <= 240:
            raise ValueError("minutes must be between 0.05 and 240")
        self.row_samples = max(nbins, int(round(self.fs * row_s)))
        self.row_s = self.row_samples / self.fs
        self.nbins = int(nbins)
        cap_rows = max(8, int(round(self.minutes * 60.0 / self.row_s)))
        self.capacity = cap_rows * self.row_samples                  # whole rows: a row never straddles the ring end
        nbytes = self.capacity * BYTES_PER_SAMPLE
        mode, directory = plan_storage(nbytes, storage, cache_dir)
        if directory is not None:
            cleanup_stale(directory)
        self.mode, self.dir = mode, directory
        self.closed = False
        self.ring = IqRing(self.capacity, directory, f"{self.id}.iq")
        try:
            self.hist = SpecHistory(cap_rows + 2, self.nbins, directory, f"{self.id}.spec")
        except Exception:
            self.ring.close()
            raise
        self.index = TimeIndex(self.fs)
        self._an = SpectrumAnalyzer(self.fs, self.nbins, smoothing=0.0, max_segments=row_segments)
        self._carry = np.zeros(0, dtype=np.complex64)
        self.created = time.time()
        self.stopped = False                                         # capture paused (receiver lost or user stop)

    # ---- writing (capture thread)
    @property
    def head_sample(self) -> int:
        return self.ring.total

    @property
    def head_row(self) -> int:
        return self.ring.total // self.row_samples

    @property
    def oldest_row(self) -> int:
        """First row whose IQ and spectrum are both still available."""
        return max(self.hist.oldest, -(-self.ring.oldest // self.row_samples))

    def feed(self, iq: np.ndarray, wall: float | None = None) -> list[tuple[int, np.ndarray]]:
        """Add complex samples (any length).  Returns the completed rows [(row index, float32 dB shifted spectrum)]."""
        if self.closed:
            return []
        wall = time.time() if wall is None else wall
        iq = np.asarray(iq, dtype=np.complex64)
        if len(self._carry):
            iq = np.concatenate([self._carry, iq])
        rs = self.row_samples
        n = len(iq) // rs * rs
        self._carry = iq[n:].copy() if n < len(iq) else self._carry[:0]
        out = []
        for i in range(0, n, rs):
            blk = iq[i:i + rs]
            end_wall = wall - (n - i - rs) / self.fs
            out.append(self._row(blk, end_wall))
        return out

    def _row(self, blk: np.ndarray, wall_end: float) -> tuple[int, np.ndarray]:
        s0 = self.ring.total
        self.ring.write(complex_to_u8(blk))
        self.index.add_block(s0, len(blk), wall_end)
        self._an.process(blk)
        db = self._an.db.copy()
        row = s0 // self.row_samples
        self.hist.put(row, db)
        if row % 64 == 0:
            self.index.trim(self.ring.oldest)
        return row, db

    def mark_resumed(self, wall: float | None = None) -> None:
        """The capture was paused and restarted on the same settings: the next samples start a new time segment."""
        wall = time.time() if wall is None else wall
        self._carry = self._carry[:0]
        self.index.mark_gap(self.ring.total, wall, max(0.0, wall - self.index.time_of(self.ring.total)))
        self.stopped = False

    # ---- reading (any thread)
    def read_iq(self, s0: int, s1: int) -> tuple[int, np.ndarray]:
        first, u8 = self.ring.read(s0, int(s1) - int(s0))
        return first, u8_to_complex(u8)

    def iter_iq(self, s0: int, s1: int, chunk: int):
        """Yield (first sample, complex64 chunk) for ``[s0, s1)`` in chunks (clipped to what is available)."""
        s = max(int(s0), self.ring.oldest)
        s1 = min(int(s1), self.ring.total)
        while s < s1:
            first, u8 = self.ring.read(s, min(chunk, s1 - s))
            if len(u8):
                yield first, u8_to_complex(u8)
            s = max(s + 1, first + len(u8) // 2) if len(u8) else s + chunk

    def info(self) -> dict:
        r = self.ring
        head, old = self.head_row, self.oldest_row
        return {"id": self.id, "center_hz": self.center_hz, "sample_rate": self.fs, "minutes": self.minutes,
                "mode": self.mode, "path": str(r.path) if r.path else None, "bytes": r.capacity * BYTES_PER_SAMPLE,
                "row_s": self.row_s, "row_samples": self.row_samples, "nbins": self.nbins,
                "head_row": head, "oldest_row": old, "head_sample": r.total,
                "t_head": self.index.time_of(r.total), "t_oldest": self.index.time_of(old * self.row_samples),
                "created": self.created}

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.ring.close()
        self.hist.close()
