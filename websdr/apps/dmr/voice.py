"""DMR voice: the 72-bit AMBE+2 frames of a burst and the interface to the vocoder.

The vocoder is mbelib 1.3.0 (ISC licence), whose sources are in ``mbelib/``.  They are compiled once with the C compiler of the computer
into the user's cache and called through ctypes.  Without a compiler an mbelib installed on the system is used, if there is one;
otherwise ``Vocoder.prepare`` installs a compiler with pip, in the background, when the app is first used.

The interleaving tables are the usual DMR AMBE schedule (dsd, ISC licence: dmr_const.h; also dmr_utils3, GPL-3.0).
"""
from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import logging
import os
import platform
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import numpy as np

from tetra_sdr.codec import ensure_compiler, find_compiler, offline

from .coding import GOLAY_23_12

log = logging.getLogger("websdr.dmr")

RATE = 8000
FRAME = 160                                        # samples of 20 ms
_W = [0, 1] * 11 + [0, 2] * 7                      # first bit of each dibit -> row and column of the 4 x 24 frame
_X = [23, 10, 22, 9, 21, 8, 20, 7, 19, 6, 18, 5, 17, 4, 16, 3, 15, 2, 14, 1, 13, 0, 12, 10, 11, 9, 10, 8, 9, 7, 8, 6, 7, 5, 6, 4]
_Y = [0, 2] * 4 + [0, 3] * 2 + [1, 3] * 12         # second bit
_Z = [5, 3, 4, 2, 3, 1, 2, 0, 1, 13, 0, 12, 22, 11, 21, 10, 20, 9, 19, 8, 18, 7, 17, 6, 16, 5, 15, 4, 14, 3, 13, 2, 12, 1, 11, 0]


def voice_frames(b: np.ndarray) -> np.ndarray:
    """264 bits of a voice burst -> its three frames, ``(3, 4, 24)``, in the layout mbelib expects."""
    v = np.concatenate((b[:108], b[156:264])).reshape(3, 36, 2)
    out = np.zeros((3, 4, 24), np.uint8)
    out[:, _W, _X] = v[:, :, 0]
    out[:, _Y, _Z] = v[:, :, 1]
    return out


def frame_bits(frames: np.ndarray) -> np.ndarray:
    """Inverse of ``voice_frames``: the 216 voice bits of a burst."""
    v = np.empty((3, 36, 2), np.uint8)
    v[:, :, 0] = frames[:, _W, _X]
    v[:, :, 1] = frames[:, _Y, _Z]
    return v.ravel()


def frame_errors(frames: np.ndarray) -> tuple[int, int]:
    """(bit errors, bits looked at) in the first, Golay protected, word of each frame."""
    _, e = GOLAY_23_12.decode(frames[:, 0, :0:-1])
    return int(np.where(e < 0, 4, e).sum()), 23 * len(frames)


SRC = Path(__file__).parent / "mbelib"


def cache_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "websdr" / "mbelib"


def build_mbelib() -> Path:
    """The compiled bundled mbelib; built the first time and whenever the sources change.  Raises RuntimeError or OSError."""
    files = sorted(f for f in SRC.iterdir() if f.suffix in (".c", ".h"))
    h = hashlib.sha256(f"{sys.platform} {platform.machine()}".encode())
    for f in files:
        h.update(f.read_bytes())
    ext = {"win32": ".dll", "darwin": ".dylib"}.get(sys.platform, ".so")
    out = cache_dir() / f"mbe-{h.hexdigest()[:16]}{ext}"
    if out.exists():
        return out
    cc = find_compiler()
    if not cc:
        raise RuntimeError("no C compiler found (gcc, clang or zig)")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as td:            # renamed when complete: two servers may start at once
        tmp = Path(td) / out.name
        cmd = cc + ["-O2", "-w", "-shared"] + ([] if os.name == "nt" else ["-fPIC"]) + ["-o", str(tmp)]
        cmd += [str(f) for f in files if f.suffix == ".c"] + ([] if os.name == "nt" else ["-lm"])
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired as e:
            raise RuntimeError("the compiler did not finish") from e
        if p.returncode:
            log.warning("compiling mbelib failed:\n%s", p.stderr[-1500:])
            raise RuntimeError("compiling mbelib failed, see the log of the server")
        os.replace(tmp, out)
    return out


class Vocoder:
    """AMBE+2 3600x2450 through mbelib (``mbe_processAmbe3600x2450Frame``): the bundled one, else the one of the system."""

    def __init__(self) -> None:
        self.lib, self.reason = None, ""
        self._thread: threading.Thread | None = None
        self._load()

    def prepare(self) -> None:
        """Get the missing compiler and build, without waiting.  Tried once per run of the server."""
        if self.available or self._thread is not None or offline() or find_compiler():
            return

        def work():
            try:
                ensure_compiler(log.info)
            except RuntimeError as e:
                self.reason = f"no voice: {e} (signalling works without it)"
                return
            self._load()
        self.reason = "preparing the voice decoder: installing a C compiler (about 100 MB, only once)..."
        self._thread = threading.Thread(target=work, name="dmr-voice-setup", daemon=True)
        self._thread.start()

    def _load(self) -> None:
        try:
            name = str(build_mbelib())
        except (OSError, RuntimeError) as e:
            self.reason = f"no voice: {e} (signalling works without it)"
            name = ctypes.util.find_library("mbe")
            if not name:
                log.warning("%s", self.reason)
                return
        try:
            lib = ctypes.CDLL(name)
            p = ctypes.c_void_p
            lib.mbe_initMbeParms.argtypes, lib.mbe_initMbeParms.restype = [p, p, p], None
            # (short *aout, int *errs, int *errs2, char *err_str, char ambe_fr[4][24], char ambe_d[49], mbe_parms *cur, *prev, *prev_enhanced, int uvquality)
            lib.mbe_processAmbe3600x2450Frame.argtypes = [p, p, p, p, p, p, p, p, p, ctypes.c_int]
            lib.mbe_processAmbe3600x2450Frame.restype = None
        except (OSError, AttributeError) as e:
            self.reason = f"mbelib was found but cannot be used: {e}"
            log.warning("%s", self.reason)
            return
        self.lib, self.reason = lib, ""                                # last: other threads look at lib

    @property
    def available(self) -> bool:
        return self.lib is not None

    def new_state(self):
        """Decoder memory of one call: three mbe_parms (about 1.2 kB each), far oversized."""
        st = [ctypes.create_string_buffer(32768) for _ in range(3)]
        self.lib.mbe_initMbeParms(*st)
        return st

    def decode(self, state, frames: np.ndarray) -> np.ndarray:
        """Frames ``(n, 4, 24)`` -> ``160 n`` int16 samples at 8 kHz."""
        out = np.zeros((len(frames), FRAME), np.int16)
        errs, errs2 = ctypes.c_int(0), ctypes.c_int(0)
        text, d = ctypes.create_string_buffer(4096), ctypes.create_string_buffer(256)
        for i, f in enumerate(np.ascontiguousarray(frames, np.int8)):
            pcm = (ctypes.c_short * 1024)()
            fr = ctypes.create_string_buffer(f.tobytes(), 128)
            self.lib.mbe_processAmbe3600x2450Frame(pcm, ctypes.byref(errs), ctypes.byref(errs2), text, fr, d, *state, 3)
            out[i] = pcm[:FRAME]
        return out.ravel()
