"""Validation harness: run the rtl_433 Python port on the captures of rtl_433_tests and compare with the expected JSON.

The captures (``.cu8`` IQ files and the ``.json`` that rtl_433 printed for them) live in
https://github.com/merbanan/rtl_433_tests (GPL-2.0). They are NOT stored in this repository. Location, in order:

1. ``$RTL433_TESTS`` (the checkout root that contains the ``tests/`` directory), else
2. ``~/.cache/websdr/rtl433_tests``.

Fetch the directories you need (sparse, blobless, nothing else is downloaded)::

    python -m tests.rtl433_harness fetch nexus prologue ...
    python -m tests.rtl433_harness report [dir ...]         # pass rates per directory (default: all fetched)
    python -m tests.rtl433_harness show tests/nexus/03/g027_433.92M_250k.cu8     # one capture, event by event

Tests that use it skip when the data is missing. ``expected`` events are only counted for models that a registered
device can produce (every string literal of the device modules is a candidate model name), so unported devices never
count as failures.

Match levels (``compare``): ``strict`` = same keys and values (floats within 1e-3 absolute / 5e-6 relative),
``lenient`` = every key the expected event has that we also output matches and ``model``/``id`` agree (tolerates key
renames between the rtl_433 version that made the JSON and the ported one), ``model`` = only the model matches.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

REPO_URL = "https://github.com/merbanan/rtl_433_tests"
META_KEYS = {"time", "protocol", "rssi", "snr", "noise", "mod", "freq", "freq1", "freq2", "range", "id_"}
DEFAULT_RATE = 250000
DEFAULT_FREQ = 433.92e6


def tests_root() -> Path:
    env = os.environ.get("RTL433_TESTS")
    if env:
        return Path(env)
    return Path.home() / ".cache" / "websdr" / "rtl433_tests"


def available(dirs: Optional[Iterable[str]] = None) -> bool:
    root = tests_root() / "tests"
    if not root.is_dir():
        return False
    return all((root / d).is_dir() for d in dirs) if dirs else True


def fetch(dirs: Iterable[str]) -> None:
    """Clone (blobless, sparse) if needed and add the given ``tests/<dir>`` directories."""
    root = tests_root()
    if not (root / ".git").is_dir():
        root.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--filter=blob:none", "--sparse", "--depth=1", REPO_URL, str(root)],
                       check=True)
    subprocess.run(["git", "-C", str(root), "sparse-checkout", "add"] + ["tests/%s" % d for d in dirs], check=True)


# --- capture parameters -----------------------------------------------------------------------------------------------
def capture_params(path: Path) -> tuple[int, float]:
    """(sample_rate, centre_freq_hz) of a capture, from the file name tokens (``433.92M``, ``250k``) or a
    ``samplerate`` file in the directory (or its parent), like rtl_433 does. Defaults 250 kS/s, 433.92 MHz."""
    rate, freq = DEFAULT_RATE, DEFAULT_FREQ
    for d in (path.parent.parent, path.parent):
        sr = d / "samplerate"
        if sr.is_file():
            try:
                rate = int(float(sr.read_text().split()[0]))
            except (ValueError, IndexError):
                pass
    for tok in re.split(r"[_\-]", path.stem):
        m = re.fullmatch(r"(\d+(?:\.\d+)?)([MkK])", tok)
        if not m:
            continue
        v = float(m.group(1))
        if m.group(2) == "M":
            freq = v * 1e6
        else:
            rate = int(v * 1e3)
    return rate, freq


def find_captures(dirs: Optional[Iterable[str]] = None) -> list[Path]:
    root = tests_root() / "tests"
    names = list(dirs) if dirs else sorted(p.name for p in root.iterdir() if p.is_dir())
    out: list[Path] = []
    for n in names:
        for ext in IQ_EXTENSIONS:
            out.extend(sorted((root / n).rglob("*" + ext)))
    return out


IQ_EXTENSIONS = (".cu8", ".cs8", ".cs16")


def read_iq(path: Path):
    """Capture file -> CU8 bytes. ``.cs8`` is signed 8 bit (xor 0x80); ``.cs16`` is signed 16 bit, normalised to a peak
    of ~0.9 of full scale because those captures are often very weak (the detector's levels are absolute)."""
    import numpy as np
    raw = path.read_bytes()
    if path.suffix == ".cs8":
        return (np.frombuffer(raw, dtype=np.uint8) ^ 0x80).tobytes()
    if path.suffix == ".cs16":
        x = np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype(np.float64)
        pk = float(np.max(np.abs(x))) if len(x) else 0.0
        if pk > 0:
            x *= 0.9 * 127.5 / pk
        return np.clip(np.round(x + 127.5), 0, 255).astype(np.uint8).tobytes()
    return raw


def load_expected(path: Path) -> list[dict]:
    js = path.with_suffix(".json")
    if not js.is_file():
        return []
    out = []
    for line in js.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _strip(ev: dict) -> dict:
    return {k: v for k, v in ev.items() if k not in META_KEYS}


# --- models of the registered devices ---------------------------------------------------------------------------------
_models_cache: Optional[set] = None


def registered_models() -> set:
    """Every string constant of the registered device modules (superset of the model names they can emit)."""
    global _models_cache
    if _models_cache is None:
        from websdr.apps.ism.rtl433 import all_templates
        mods = {sys.modules[d.module].__file__ for d in all_templates()}
        out: set = set()
        for f in mods:
            for node in ast.walk(ast.parse(Path(f).read_text())):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    out.add(node.value)
        _models_cache = out
    return _models_cache


def reset_models_cache() -> None:
    global _models_cache
    _models_cache = None


# --- comparison ---------------------------------------------------------------------------------------------------------
def _veq(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= 1e-3 + 5e-6 * abs(a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_veq(x, y) for x, y in zip(a, b))
    return a == b


def match_level(exp: dict, got: dict) -> int:
    """3 strict, 2 lenient, 1 model only, 0 no match."""
    e, g = _strip(exp), _strip(got)
    if e.get("model") != g.get("model"):
        return 0
    if set(e) == set(g) and all(_veq(e[k], g[k]) for k in e):
        return 3
    common = set(e) & set(g)
    if "id" in e and "id" in g and not _veq(e["id"], g["id"]):
        return 1
    if all(_veq(e[k], g[k]) for k in common) and len(common) >= max(1, len(e) // 2):
        return 2
    return 1


@dataclass
class Result:
    path: Path
    expected: list = field(default_factory=list)   # expected events of registered models
    got: list = field(default_factory=list)
    strict: int = 0
    lenient: int = 0          # strict + lenient
    model: int = 0            # any level >= 1
    extra: list = field(default_factory=list)      # got events not matched by any expected
    seconds: float = 0.0


def compare(expected: list, got: list) -> tuple[int, int, int, list]:
    """Greedy multiset matching. Returns (strict, lenient_or_better, model_or_better, unmatched got events)."""
    remaining = list(got)
    counts = [0, 0, 0]
    for exp in expected:
        best, bi = 0, -1
        for i, g in enumerate(remaining):
            lv = match_level(exp, g)
            if lv > best:
                best, bi = lv, i
                if lv == 3:
                    break
        if bi >= 0:
            remaining.pop(bi)
            if best >= 3:
                counts[0] += 1
            if best >= 2:
                counts[1] += 1
            counts[2] += 1
    return counts[0], counts[1], counts[2], remaining


def run_capture(path: Path, devices=None, **kw) -> Result:
    import time
    from websdr.apps.ism.rtl433 import decode_iq
    rate, freq = capture_params(path)
    t0 = time.perf_counter()
    got = decode_iq(read_iq(path), rate, freq, devices=devices, **kw)
    dt = time.perf_counter() - t0
    models = registered_models()
    exp = [e for e in load_expected(path) if e.get("model") in models]
    s, l, m, extra = compare(exp, got)
    return Result(path, exp, got, s, l, m, extra, dt)


def summarize(results: list[Result]) -> dict:
    n_exp = sum(len(r.expected) for r in results)
    return {
        "captures": len(results),
        "captures_with_expected": sum(1 for r in results if r.expected),
        "expected": n_exp,
        "strict": sum(r.strict for r in results),
        "lenient": sum(r.lenient for r in results),
        "model": sum(r.model for r in results),
        "extra": sum(len(r.extra) for r in results),
        "seconds": sum(r.seconds for r in results),
    }


def _cli(argv: list) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    if not argv:
        print(__doc__)
        return 1
    cmd, args = argv[0], argv[1:]
    if cmd == "fetch":
        fetch(args)
        return 0
    if cmd == "report":
        res = [run_capture(p) for p in find_captures(args or None)]
        for r in res:
            if r.expected or r.extra:
                print("%-70s exp %2d strict %2d lenient %2d model %2d extra %2d  %.2fs" % (
                    str(r.path.relative_to(tests_root() / "tests")), len(r.expected), r.strict, r.lenient, r.model,
                    len(r.extra), r.seconds))
        print(json.dumps(summarize(res)))
        return 0
    if cmd == "show":
        p = Path(args[0])
        if not p.is_absolute():
            p = tests_root() / args[0]
        r = run_capture(p)
        print("expected:")
        for e in r.expected:
            print("  ", _strip(e))
        print("got:")
        for g in r.got:
            print("  ", _strip(g))
        return 0
    print("unknown command", cmd)
    return 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
