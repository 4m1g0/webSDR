"""Optional C versions of the loops that take most of the CPU, for small computers such as a Raspberry Pi.

    lib = native.get("lrpt")            # a ctypes library, or None: use the numpy code

The first ``get`` compiles ``<name>.c`` in a thread, with the C compiler of the computer, into the user's cache; until it is ready, and for ever if
there is no compiler, it returns None.  The callers keep all the state in Python, so they can change from one to the other at any call.
``WEBSDR_NATIVE=0`` turns it off.
"""
from __future__ import annotations

import ctypes
import hashlib
import logging
import os
import platform
import subprocess
import sys
import tempfile
import threading
from ctypes import c_char_p, c_double, c_float, c_int, c_int64, c_uint32, c_void_p
from pathlib import Path

from tetra_sdr.codec import find_compiler

log = logging.getLogger("websdr.native")

SRC = Path(__file__).parent
FLAGS = ["-std=c99", "-O3", "-ffp-contract=off", "-fno-math-errno", "-fno-trapping-math", "-w", "-shared"] + ([] if os.name == "nt" else ["-fPIC"])
# function -> (result, arguments); the pointers are numpy data
API = {
    "adsb": {
        "adsb_mag": (None, [c_void_p, c_int64, c_void_p]),
        "adsb_half": (None, [c_void_p, c_int64, c_void_p, c_void_p]),
        "adsb_find": (c_int64, [c_void_p, c_int64, c_float, c_uint32, c_void_p]),
    },
    "dsp": {
        "dsp_fir": (c_int, [c_void_p, c_int64, c_int, c_void_p, c_int64, c_int64, c_int64, c_int64, c_int64, c_void_p]),
        "dsp_mix": (None, [c_void_p, c_int64, c_double, c_double, c_void_p]),
        "dsp_mix_real": (None, [c_void_p, c_int64, c_double, c_double, c_void_p]),
        "dsp_fm": (None, [c_void_p, c_int64, c_void_p, c_float, c_void_p]),
        "dsp_stereo": (None, [c_void_p, c_int64, c_double, c_double, c_void_p, c_void_p, c_int64, c_void_p]),
        "dsp_costas": (None, [c_void_p, c_int64, c_void_p, c_void_p]),
        "dsp_u8": (None, [c_void_p, c_int64, c_void_p]),
    },
    "ism": {
        "ism_package": (c_int, [c_void_p, c_void_p, c_int64, c_void_p, c_void_p]),
        "ism_fsk_classic": (None, [c_void_p, c_int64, c_void_p]),
        "ism_fsk_minmax": (None, [c_void_p, c_int64, c_int, c_int64, c_int, c_void_p]),
        "ism_pcm_tune": (None, [c_void_p, c_void_p, c_int64, c_void_p, c_void_p]),
        "ism_pcm": (c_int, [c_void_p, c_void_p, c_int64, c_void_p, c_void_p, c_void_p, c_void_p, c_void_p]),
        "ism_ppm": (c_int, [c_void_p, c_int64, c_void_p, c_void_p, c_void_p, c_void_p]),
        "ism_pwm": (c_int, [c_void_p, c_void_p, c_int64, c_void_p, c_void_p, c_void_p, c_void_p]),
        "ism_manchester": (c_int, [c_void_p, c_void_p, c_int64, c_void_p, c_void_p, c_void_p, c_void_p]),
        "ism_search": (c_int64, [c_void_p, c_int64, c_int64, c_int64, c_char_p, c_int64]),
    },
    "lrpt": {
        "lrpt_mix": (None, [c_void_p, c_int64, c_double, c_double, c_void_p]),
        "lrpt_track": (None, [c_void_p, c_int64, c_int64, c_void_p, c_double, c_double, c_void_p]),
        "lrpt_timing": (c_int64, [c_void_p, c_int64, c_int64, c_int64, c_int64, c_int, c_double, c_double, c_double, c_void_p, c_void_p, c_void_p, c_int64]),
        "lrpt_viterbi": (c_int, [c_void_p, c_int64, c_int64, c_void_p, c_void_p]),
        "lrpt_huffman": (c_int, [c_void_p, c_int64, c_int, c_void_p, c_void_p, c_void_p, c_void_p, c_void_p, c_void_p]),
    },
    "tetra": {
        "tetra_mix": (None, [c_void_p, c_int64, c_double, c_double, c_void_p]),
        "tetra_decimate": (None, [c_void_p, c_int64, c_int64, c_void_p, c_int64, c_void_p]),
        "tetra_search": (c_int64, [c_void_p, c_int64, c_int, c_void_p, c_void_p, c_void_p, c_int, c_void_p, c_int64]),
        "tetra_scramble": (None, [c_void_p, c_int64, c_uint32, c_void_p]),
        "tetra_decode": (c_int, [c_void_p, c_int64, c_uint32, c_int64, c_void_p, c_int64, c_void_p, c_void_p]),
        "tetra_nearest": (c_int, [c_void_p, c_int, c_uint32, c_void_p]),
    },
}
ON = os.environ.get("WEBSDR_NATIVE", "1") != "0"
_libs: dict[str, ctypes.CDLL | None] = {}
_threads: dict[str, threading.Thread] = {}
_lock = threading.Lock()


def cache_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "websdr" / "native"


def _this_cpu() -> list[str]:
    """What identifies the vector instructions of this processor (Linux), to compile for it and not to use the file on another one."""
    try:
        lines = Path("/proc/cpuinfo").read_text().splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    return sorted({x for x in lines if x.startswith(("flags", "Features", "CPU part"))})


def build(name: str) -> Path:
    """The compiled library; built the first time and whenever the source changes.  Raises RuntimeError or OSError."""
    src, cpu = SRC / f"{name}.c", _this_cpu()
    h = hashlib.sha256(f"{sys.platform} {platform.machine()} {FLAGS} {cpu}".encode() + (SRC / "common.h").read_bytes() + src.read_bytes())
    out = cache_dir() / f"{name}-{h.hexdigest()[:16]}{ {'win32': '.dll', 'darwin': '.dylib'}.get(sys.platform, '.so') }"
    if out.exists():
        return out
    cc = find_compiler()
    if not cc:
        raise RuntimeError("no C compiler found")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as td:            # renamed when complete: two servers may start at once
        tmp = Path(td) / out.name
        for extra in [["-march=native"], []] if cpu else [[]]:          # not every compiler knows it
            try:
                p = subprocess.run(cc + FLAGS + extra + ["-o", str(tmp), str(src)] + ([] if os.name == "nt" else ["-lm"]), capture_output=True, text=True, timeout=600)
            except subprocess.TimeoutExpired as e:
                raise RuntimeError("the compiler did not finish") from e
            if not p.returncode:
                break
        if p.returncode:
            raise RuntimeError(f"the compiler failed: {p.stderr[-1500:]}")
        os.replace(tmp, out)
    return out


def _load(name: str) -> None:
    try:
        lib = ctypes.CDLL(str(build(name)))
        for f, (result, args) in API[name].items():
            getattr(lib, f).restype, getattr(lib, f).argtypes = result, args
    except (OSError, RuntimeError, AttributeError) as e:
        log.info("%s: using the Python version (%s)", name, e)
        return
    _libs[name] = lib


def get(name: str) -> ctypes.CDLL | None:
    if not ON:
        return None
    lib = _libs.get(name)                                              # some callers ask thousands of times per second
    if lib is not None:
        return lib
    if name not in _threads:
        with _lock:
            if name not in _threads:
                _threads[name] = t = threading.Thread(target=_load, args=(name,), name=f"native-{name}", daemon=True)
                t.start()
    return _libs.get(name)


def wait(name: str) -> ctypes.CDLL | None:
    """As ``get``, once it has been compiled: for the tests and the command line."""
    get(name)
    if ON:
        _threads[name].join()
    return get(name)
