"""TETRA speech: ETSI EN 300 395-2 reference codec, fetched and built on demand.

The ETSI C sources are not redistributed with this project. `setup()` downloads the official zip from etsi.org,
verifies its MD5, applies the changes needed to compile on a modern 64-bit system (done here in Python, so neither
`patch` nor `git` is needed) and builds `cdecoder` + `sdecoder` with whatever C compiler is available. Everything
lives in the user cache directory.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import numpy as np

URL = "http://www.etsi.org/deliver/etsi_en/300300_300399/30039502/01.03.01_60/en_30039502v010301p0.zip"
MD5 = "a8115fe68ef8f8cc466f4192572a1e3e"

_SRCS = {
    "cdecoder": ["cdecoder.c", "cdec_tet.c", "sub_cd.c", "tetra_op.c"],
    "sdecoder": ["sdecoder.c", "sdec_tet.c", "sub_sc_d.c", "sub_dsp.c", "fbas_tet.c", "fexp_tet.c",
                 "fmat_tet.c", "tetra_op.c"],
}
EXE = ".exe" if os.name == "nt" else ""


def codec_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "tetra-sdr" / "etsi-codec"


def binaries() -> tuple[Path, Path] | None:
    d = codec_dir()
    c, s = d / f"cdecoder{EXE}", d / f"sdecoder{EXE}"
    return (c, s) if c.exists() and s.exists() else None


def find_compiler() -> list[str] | None:
    env = os.environ.get("CC")
    for cand in ([env] if env else []) + ["cc", "gcc", "clang"]:
        exe = shutil.which(cand.split()[0])
        if exe:
            return [exe] + cand.split()[1:]
    zig = shutil.which("zig")
    return [zig, "cc"] if zig else None


def _port_sources(src: Path) -> None:
    """Make the 1996 sources build on 64-bit systems (same changes as osmo-tetra's patch series)."""
    for f in src.iterdir():
        if f.suffix.lower() not in (".c", ".h"):
            continue
        t = f.read_text(encoding="latin-1")
        t = re.sub(r"typedef\s+short\s+Word16;", "#include <stdint.h>\ntypedef int16_t Word16;", t)
        t = re.sub(r"typedef\s+long\s+Word32;", "typedef int32_t Word32;", t)
        t = re.sub(r"\bround\b", "etsi_round", t)   # clashes with C99 round()
        f.write_text(t, encoding="latin-1")


def setup(log=print, force: bool = False) -> tuple[Path, Path]:
    if not force and (b := binaries()):
        return b
    cc = find_compiler()
    if not cc:
        raise RuntimeError(
            "A C compiler is needed once to build the speech codec (gcc, clang or `zig cc`).\n"
            "  Linux: install gcc (e.g. `sudo dnf install gcc` / `sudo apt install build-essential`)\n"
            "  macOS: `xcode-select --install`     Windows: install MSYS2/MinGW gcc, or `pip install ziglang`")
    d = codec_dir()
    shutil.rmtree(d, ignore_errors=True)
    src = d / "src"
    src.mkdir(parents=True)
    log(f"Downloading the ETSI reference codec from etsi.org ...")
    req = urllib.request.Request(URL, headers={"User-Agent": "tetra-sdr/0.1 (codec setup)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    if hashlib.md5(data).hexdigest() != MD5:
        raise RuntimeError("Downloaded codec zip has an unexpected MD5; refusing to build it.")
    zpath = d / "codec.zip"
    zpath.write_bytes(data)
    with zipfile.ZipFile(zpath) as z:
        for name in z.namelist():
            if name.upper().startswith("C-CODE/") and not name.endswith("/"):
                (src / Path(name).name.lower()).write_bytes(z.read(name))
    _port_sources(src)
    for exe, files in _SRCS.items():
        log(f"Building {exe} with {' '.join(cc)} ...")
        cmd = cc + ["-O2", "-w", "-I", str(src), "-o", str(d / f"{exe}{EXE}")] + [str(src / f) for f in files]
        if os.name != "nt":
            cmd.append("-lm")
        p = subprocess.run(cmd, capture_output=True, text=True)
        if p.returncode:
            raise RuntimeError(f"Compiling {exe} failed:\n{p.stderr[-1500:]}")
    log(f"Codec ready in {d}")
    return binaries()  # type: ignore[return-value]


# ------------------------------------------------------------------------------------------- decoding

def _block(type4: np.ndarray) -> np.ndarray:
    """One 432-bit traffic burst -> the 690-short frame that cdecoder reads (same layout as osmo-tetra)."""
    blk = np.zeros(690, dtype="<i2")
    for i in range(6):
        blk[115 * i] = 0x6B21 + i
    soft = np.where(type4 == 1, -127, 127).astype("<i2")
    blk[1:115] = soft[0:114]
    blk[116:230] = soft[114:228]
    blk[231:345] = soft[228:342]
    blk[346:436] = soft[342:432]
    return blk


class SpeechDecoder:
    def __init__(self):
        b = binaries()
        if not b:
            raise RuntimeError("Speech codec not built yet. Run: tetra-sdr setup-codec")
        self.cdec, self.sdec = b

    def decode(self, frames: list[np.ndarray]) -> tuple[np.ndarray, float]:
        """List of 432-bit type-4 traffic bursts -> (int16 PCM at 8 kHz, fraction of bad frames)."""
        if not frames:
            return np.zeros(0, dtype=np.int16), 0.0
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            np.concatenate([_block(f) for f in frames]).tofile(t / "in.bin")
            for exe, a, b in ((self.cdec, "in.bin", "ch.bin"), (self.sdec, "ch.bin", "pcm.bin")):
                p = subprocess.run([str(exe), str(t / a), str(t / b)], capture_output=True, timeout=120)
                if not (t / b).exists():
                    raise RuntimeError(f"{exe.name} failed: {p.stderr.decode(errors='replace')[:300]}")
            ch = np.fromfile(t / "ch.bin", dtype="<i2").reshape(-1, 138)
            pcm = np.fromfile(t / "pcm.bin", dtype="<i2")
        bad = float(ch[:, 0].mean()) if len(ch) else 0.0
        return pcm.astype(np.int16), bad
