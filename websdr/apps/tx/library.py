"""Capture library: lossless signed 8-bit interleaved IQ (``.cs8``) plus a ``.json`` sidecar, in ``<data dir>/library``.

Item ids are generated here (``YYYYmmdd-HHMMSS-<n>``, ``[A-Za-z0-9_-]`` only) and are the only thing that ever becomes part of a path,
so a name sent by a client cannot leave the directory.  The display name and note are free text stored in the sidecar.

Sidecar fields: ``id, name, note, centre_hz, sample_rate, gain, source`` (radio name), ``source_kind`` (rtl, hackrf, pluto, ...),
``start_time`` (epoch s), ``duration_s, n_samples, scale`` (float amplitude that int8 127 stands for; 1.0 for 8-bit radios),
``format`` ("cs8"), ``origin`` (capture / trim / import), ``parent``, ``occupied`` ({lo_hz, hi_hz, width_hz}: offsets from the centre).
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import zipfile
from pathlib import Path

import numpy as np

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CHUNK = 1 << 20                              # samples per streaming block
IQ_EXT = {".cs8": "cs8", ".bin": "cs8", ".cu8": "cu8", ".cs16": "cs16", ".cf32": "cf32"}
BPS = {"cs8": 2, "cu8": 2, "cs16": 4, "cf32": 8}
MAX_TEXT = 200


class LibraryError(ValueError):
    pass


def text(v, limit=MAX_TEXT) -> str:
    return re.sub(r"[\x00-\x1f]", " ", str(v or "")).strip()[:limit]


# ------------------------------------------------------------------------------------------------ DSP helpers
def iter_cs8(path, block=CHUNK, start=0, count=None):
    """Yield complex64 blocks (|x| <= 1) of ``count`` samples from sample ``start``."""
    left = None if count is None else int(count)
    with open(path, "rb") as f:
        f.seek(2 * int(start))
        while left is None or left > 0:
            n = block if left is None else min(block, left)
            raw = f.read(2 * n)
            raw = raw[: len(raw) // 2 * 2]
            if not raw:
                return
            x = np.frombuffer(raw, np.int8).astype(np.float32) / 127.0
            yield (x[0::2] + 1j * x[1::2]).astype(np.complex64)
            if left is not None:
                left -= len(raw) // 2


def n_samples(path) -> int:
    return os.path.getsize(path) // 2


def envelope_db(path, window: int) -> np.ndarray:
    """Mean power in dB (re 8-bit full scale) of consecutive ``window``-sample blocks of the whole file."""
    out = []
    for blk in iter_cs8(path, block=window * max(1, CHUNK // window)):
        k = len(blk) // window
        if k:
            p = (blk[: k * window].real ** 2 + blk[: k * window].imag ** 2).reshape(k, window).mean(axis=1)
            out.append(p)
    if not out:
        return np.zeros(0)
    return 10 * np.log10(np.concatenate(out) + 1e-9)


def occupied_bandwidth(path, rate: float) -> dict:
    """Frequency span (offsets from the centre) holding 99 % of the signal power above the noise floor; the DC bins are ignored."""
    nfft = 1024
    total = n_samples(path)
    if total < nfft:
        return {"lo_hz": -rate / 2, "hi_hz": rate / 2, "width_hz": float(rate)}
    env = envelope_db(path, nfft)
    order = np.argsort(env)[::-1][:48]                         # the loudest frames: where the burst is
    win = np.hanning(nfft).astype(np.float32)
    psd = np.zeros(nfft)
    with open(path, "rb") as f:
        for i in order:
            f.seek(2 * int(i) * nfft)
            x = np.frombuffer(f.read(2 * nfft), np.int8).astype(np.float32)
            z = x[0::2] + 1j * x[1::2]
            psd += np.abs(np.fft.fftshift(np.fft.fft(z * win))) ** 2
    mid = nfft // 2
    psd[mid - 2: mid + 3] = np.median(psd)                      # RTL DC spike
    floor = np.median(psd)
    sig = np.clip(psd - 3.0 * floor, 0, None)
    if sig.sum() <= 0:
        return {"lo_hz": -rate / 2, "hi_hz": rate / 2, "width_hz": float(rate)}
    c = np.cumsum(sig) / sig.sum()
    lo, hi = int(np.searchsorted(c, 0.005)), int(np.searchsorted(c, 0.995))
    step = rate / nfft
    lo_hz = (max(lo - 1, 0) - mid) * step
    hi_hz = (min(hi + 1, nfft - 1) - mid) * step
    return {"lo_hz": float(lo_hz), "hi_hz": float(hi_hz), "width_hz": float(hi_hz - lo_hz)}


def find_burst(path, rate: float, threshold_db: float = 10.0, margin_ms: float = 2.0) -> tuple[int, int]:
    """(start, end) sample of the part above the noise floor + ``threshold_db``, widened by ``margin_ms``."""
    w = max(16, int(rate * 50e-6))
    env = envelope_db(path, w)
    if len(env) < 4:
        raise LibraryError("capture is too short to find a burst")
    noise = float(np.percentile(env, 25))
    idx = np.nonzero(env > noise + float(threshold_db))[0]
    if len(idx) == 0:
        raise LibraryError(f"no burst found: nothing is {threshold_db:g} dB above the noise floor")
    m = int(rate * margin_ms / 1000.0)
    total = n_samples(path)
    return max(0, int(idx[0]) * w - m), min(total, (int(idx[-1]) + 1) * w + m)


def preview(path, rate: float, rows: int = 160, cols: int = 128, power_bins: int = 600) -> dict:
    total = n_samples(path)
    if total == 0:
        raise LibraryError("capture is empty")
    pb = min(power_bins, total)
    window = max(1, total // pb)
    env = envelope_db(path, window)[:pb]
    nfft = cols
    span = max(nfft, total // rows)
    win = np.hanning(nfft).astype(np.float32)
    spec = np.zeros((rows, nfft), np.float32)
    with open(path, "rb") as f:
        for r in range(rows):
            start = min(r * span, max(0, total - nfft))
            f.seek(2 * start)
            n = min(span, total - start, nfft * 6)
            x = np.frombuffer(f.read(2 * n), np.int8).astype(np.float32)
            z = (x[0::2] + 1j * x[1::2])
            k = len(z) // nfft
            if k == 0:
                continue
            fr = z[: k * nfft].reshape(k, nfft) * win
            spec[r] = (np.abs(np.fft.fftshift(np.fft.fft(fr, axis=1), axes=1)) ** 2).mean(axis=0)
    db = 10 * np.log10(spec / (127.0 ** 2 * nfft) + 1e-12)
    lo, hi = float(np.percentile(db, 5)), float(db.max())
    hi = max(hi, lo + 20)
    u8 = np.clip((db - lo) / (hi - lo) * 255, 0, 255).astype(np.uint8)
    return {"n_samples": total, "duration_s": total / rate, "power_db": [round(float(v), 1) for v in env],
            "spec": {"rows": rows, "cols": nfft, "db_lo": round(lo, 1), "db_hi": round(hi, 1),
                     "data": base64.b64encode(u8.tobytes()).decode()}}


# ------------------------------------------------------------------------------------------------ conversion
def _peak(path, fmt: str) -> float:
    """Largest |component| of a file in its own units (0 if empty)."""
    bps = BPS[fmt]
    dt = {"cs8": np.int8, "cu8": np.uint8, "cs16": "<i2", "cf32": "<f4"}[fmt]
    peak = 0.0
    with open(path, "rb") as f:
        while True:
            raw = f.read(CHUNK * bps)
            raw = raw[: len(raw) // bps * bps]
            if not raw:
                return peak
            a = np.frombuffer(raw, dt).astype(np.float64)
            if fmt == "cu8":
                a -= 127.5
            peak = max(peak, float(np.max(np.abs(a))))


def convert_file(src, fmt: str, dst) -> dict:
    """Any supported raw IQ file -> cs8 at ``dst``.  cu8 is flipped (xor 0x80, lossless); the other formats are peak normalised
    to 127 (the amplitude that 127 stands for is returned as ``scale``, in the file's own full-scale units)."""
    bps = BPS[fmt]
    if fmt == "cs8":
        scale, norm = 1.0, None
    elif fmt == "cu8":
        scale, norm = 1.0, None
    else:
        pk = _peak(src, fmt)
        full = 32768.0 if fmt == "cs16" else 1.0
        norm = 127.0 / pk if pk > 0 else 1.0
        scale = (pk / full) if pk > 0 else 1.0
    n = 0
    with open(src, "rb") as f, open(dst, "wb") as g:
        while True:
            raw = f.read(CHUNK * bps)
            raw = raw[: len(raw) // bps * bps]
            if not raw:
                break
            if fmt == "cs8":
                out = raw
            elif fmt == "cu8":
                out = (np.frombuffer(raw, np.uint8) ^ 0x80).tobytes()
            else:
                a = np.frombuffer(raw, "<i2" if fmt == "cs16" else "<f4").astype(np.float64)
                out = np.clip(np.rint(a * norm), -127, 127).astype(np.int8).tobytes()
            g.write(out)
            n += len(raw) // bps
    return {"n_samples": n, "scale": scale}


def float_to_int8_file(src_cf32, dst) -> dict:
    """Peak-normalise a temporary complex64 file into cs8 (used for radios that do not deliver 8-bit data)."""
    return convert_file(src_cf32, "cf32", dst)


# ------------------------------------------------------------------------------------------------ the library
class Library:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self._lock = threading.Lock()

    def _paths(self, id: str) -> tuple[Path, Path]:
        if not isinstance(id, str) or not ID_RE.match(id):
            raise LibraryError("invalid capture id")
        return self.dir / f"{id}.cs8", self.dir / f"{id}.json"

    def new_id(self) -> str:
        self.dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            base = time.strftime("%Y%m%d-%H%M%S")
            n = 1
            while (self.dir / f"{base}-{n}.json").exists() or (self.dir / f"{base}-{n}.cs8").exists() \
                    or (self.dir / f"{base}-{n}.cs8.part").exists():
                n += 1
            (self.dir / f"{base}-{n}.cs8.part").touch()              # reserve
            return f"{base}-{n}"

    def part_path(self, id: str) -> Path:
        return self.dir / f"{id}.cs8.part"

    def commit(self, id: str, meta: dict) -> dict:
        """Turn ``<id>.cs8.part`` into a library item with its sidecar (computing size and occupied bandwidth)."""
        cs8, js = self._paths(id)
        part = self.part_path(id)
        os.replace(part, cs8)
        n = n_samples(cs8)
        meta = {**meta, "id": id, "format": "cs8", "n_samples": n}
        rate = float(meta["sample_rate"])
        meta["duration_s"] = n / rate if rate else 0.0
        meta["occupied"] = occupied_bandwidth(cs8, rate) if n else {"lo_hz": -rate / 2, "hi_hz": rate / 2, "width_hz": rate}
        meta["name"] = text(meta.get("name")) or id
        meta["note"] = text(meta.get("note"), 1000)
        self._write_meta(js, meta)
        return meta

    @staticmethod
    def _write_meta(js: Path, meta: dict) -> None:
        tmp = js.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, indent=1))
        os.replace(tmp, js)

    def discard(self, id: str) -> None:
        for p in (self.part_path(id),):
            try:
                p.unlink()
            except OSError:
                pass

    def get(self, id: str) -> dict:
        _, js = self._paths(id)
        try:
            return json.loads(js.read_text())
        except (OSError, ValueError):
            raise LibraryError("no such capture") from None

    def list(self) -> list[dict]:
        out = []
        if self.dir.is_dir():
            for js in sorted(self.dir.glob("*.json")):
                if ID_RE.match(js.stem) and js.with_suffix(".cs8").exists():
                    try:
                        m = json.loads(js.read_text())
                        m["bytes"] = js.with_suffix(".cs8").stat().st_size
                        out.append(m)
                    except (OSError, ValueError):
                        continue
        out.sort(key=lambda m: m.get("start_time", 0), reverse=True)
        return out

    def path(self, id: str) -> Path:
        cs8, _ = self._paths(id)
        self.get(id)
        return cs8

    def update(self, id: str, **fields) -> dict:
        m = self.get(id)
        _, js = self._paths(id)
        if "name" in fields:
            m["name"] = text(fields["name"]) or m["id"]
        if "note" in fields:
            m["note"] = text(fields["note"], 1000)
        for k, lo, hi in (("centre_hz", 1.0, 1e10), ("sample_rate", 1e3, 6e7)):
            if fields.get(k) is not None:
                v = fields[k]
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                    raise LibraryError(f"{k} must be a number between {lo:g} and {hi:g}")
                m[k] = float(v) if k == "centre_hz" else int(v)
        if "sample_rate" in fields and fields["sample_rate"] is not None:
            m["duration_s"] = m["n_samples"] / m["sample_rate"]
            m["occupied"] = occupied_bandwidth(self.path(id), m["sample_rate"])
        self._write_meta(js, m)
        return m

    def delete(self, id: str) -> None:
        cs8, js = self._paths(id)
        self.get(id)
        for p in (cs8, js):
            try:
                p.unlink()
            except OSError:
                pass

    # ---- derived captures
    def trim(self, id: str, start_s: float, end_s: float, name: str | None = None) -> dict:
        m = self.get(id)
        rate = float(m["sample_rate"])
        a, b = int(round(float(start_s) * rate)), int(round(float(end_s) * rate))
        a, b = max(0, a), min(m["n_samples"], b)
        if b - a < 16:
            raise LibraryError("the selection is too short")
        return self._derive(id, m, a, b, name)

    def _derive(self, id: str, m: dict, a: int, b: int, name: str | None) -> dict:
        nid = self.new_id()
        with open(self.part_path(nid), "wb") as g:
            for blk in iter_cs8_raw(self.path(id), a, b - a):
                g.write(blk)
        meta = {k: m.get(k) for k in ("centre_hz", "sample_rate", "gain", "source", "source_kind", "scale")}
        meta.update(start_time=float(m.get("start_time", 0)) + a / float(m["sample_rate"]), origin="trim", parent=id,
                    name=name or f"{m.get('name', id)} (trim)", note=m.get("note", ""))
        return self.commit(nid, meta)

    def auto_trim(self, id: str, threshold_db: float = 10.0, margin_ms: float = 2.0, save: bool = False,
                  name: str | None = None) -> dict:
        m = self.get(id)
        a, b = find_burst(self.path(id), float(m["sample_rate"]), threshold_db, margin_ms)
        res = {"start_s": a / m["sample_rate"], "end_s": b / m["sample_rate"], "start": a, "end": b}
        if save:
            res["capture"] = self._derive(id, m, a, b, name)
        return res

    def preview(self, id: str) -> dict:
        m = self.get(id)
        return preview(self.path(id), float(m["sample_rate"]))

    # ---- import
    def import_file(self, src, fmt: str, centre_hz, sample_rate, name="", note="", gain=None, source="imported",
                    source_kind="file", start_time=None) -> dict:
        if fmt not in BPS:
            raise LibraryError(f"unsupported format {fmt!r}")
        for k, v, lo, hi in (("frequency", centre_hz, 1.0, 1e10), ("sample rate", sample_rate, 1e3, 6e7)):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise LibraryError(f"enter the {k} of the recording")
        if os.path.getsize(src) < BPS[fmt] * 16:
            raise LibraryError("file is too short")
        nid = self.new_id()
        try:
            info = convert_file(src, fmt, self.part_path(nid))
        except BaseException:
            self.discard(nid)
            raise
        return self.commit(nid, {"centre_hz": float(centre_hz), "sample_rate": int(sample_rate), "gain": gain, "source": source,
                                 "source_kind": source_kind, "scale": info["scale"], "origin": "import", "name": name,
                                 "start_time": start_time if start_time is not None else time.time()})


def iter_cs8_raw(path, start: int, count: int):
    with open(path, "rb") as f:
        f.seek(2 * start)
        left = 2 * count
        while left > 0:
            raw = f.read(min(left, 4 << 20))
            if not raw:
                return
            left -= len(raw)
            yield raw


def read_sidecar(data: dict) -> dict:
    """Frequency / rate / format from a sidecar: this app's, the FM tab's (raw, channel) or similar."""
    if not isinstance(data, dict):
        return {}
    c = data.get("centre_hz", data.get("center_hz", data.get("wideband_center_hz")))
    r = data.get("sample_rate", data.get("wideband_sample_rate"))
    if data.get("kind") == "channel":
        c = data.get("center_hz", data.get("channel_hz", data.get("freq_hz", c)))
        r = data.get("sample_rate", data.get("out_rate", r))
    return {"centre_hz": c, "sample_rate": r, "format": data.get("format"), "gain": data.get("gain"),
            "start_time": data.get("start_time"), "name": data.get("name", "")}


def unzip_iq(zpath, dest_dir: Path) -> tuple[Path, str, dict]:
    """The IQ file and sidecar inside an FM-tab export ``.zip`` -> (iq path, format, sidecar dict).  Size is bounded by the zip."""
    with zipfile.ZipFile(zpath) as z:
        names = z.namelist()
        iq = next((n for n in names if Path(n).suffix.lower() in IQ_EXT), None)
        if iq is None:
            raise LibraryError("the zip holds no IQ file (.cu8 .cs16 .cf32 .cs8 .bin)")
        side = next((n for n in names if n.lower().endswith(".json")), None)
        out = dest_dir / "unzipped.iq"
        with z.open(iq) as r, open(out, "wb") as w:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                w.write(b)
        meta = json.loads(z.read(side)) if side else {}
    return out, IQ_EXT[Path(iq).suffix.lower()], meta
