"""Channel plan of the scanner: ranges and single channels expanded into a sorted list of `Channel`, presets and the
configuration schema (validated, JSON friendly).  Pure functions, no I/O."""
from __future__ import annotations

import copy
from dataclasses import dataclass

from ... import rates
from .presets import DEFAULT_PRESETS, PRESET_IDS, preset_channels, presets_info

MODES = ("nfm", "am", "wfm", "usb", "lsb")
DEFAULT_BW = {"nfm": 12500.0, "am": 10000.0, "wfm": 200000.0, "usb": 2400.0, "lsb": 2400.0}
MAX_CHANNELS = 6000
MIN_HZ, MAX_HZ = 24e6, 1766e6
LOCKOUT_TOL_HZ = 1000.0


@dataclass(frozen=True)
class Channel:
    freq_hz: int
    mode: str = "nfm"
    bw_hz: float = 12500.0
    label: str = ""
    priority: bool = False
    band: str = ""              # id of the ready-made band the channel came from ("" for custom entries)

    def key(self) -> int:
        return int(self.freq_hz)


PRESETS = presets_info()          # metadata of the ready-made plans, see presets.py

DEFAULT_STT_PROMPT = (
    "Comunicaciones de radio en español: PMR, walkie, canal, cambio y corto, recibido, copiado, repito, unidad, central, "
    "base, torre, aeronave, solicito, autorizado, mantenga posición, rumbo, nudos, pan-pan, mayday, socorro.")

DEFAULT_CONFIG: dict = {
    "scan_mode": "list",                # "list": channel list / ranges;  "discover": sweep the ranges, lock on what is occupied
    "presets": dict(DEFAULT_PRESETS),   # ready-made plans switched on, {id: bool}; PMR446 by default
    "ranges": [],                       # custom ranges {start_hz, stop_hz, step_hz, mode, bw_hz, label, priority, enabled}
    "channels": [],                     # single channels {freq_hz, mode?, bw_hz?, label?, priority?, lockout?}
    "lockout": [],                      # frequencies (Hz) never to stop on
    "allow_wfm": False,
    "open_db": 9.0,                     # SNR to start a transmission
    "close_db": 6.0,                    # below this the signal is "gone" (hysteresis)
    "drop_db": 12.0,                    # ... or this far below the level the transmission had (0 = off)
    "hang_s": 2.0,                      # keep listening this long after the signal drops
    "min_tx_s": 0.6,                    # shorter transmissions are discarded (noise blips)
    "max_tx_s": 180.0,                  # longer ones are split; a stuck carrier is locked out for a while
    "priority_period_s": 2.0,
    "temp_lockout_s": 120.0,
    "sample_rate": 1024000,
    "gain": None,
    "ppm": 0,
    "max_extra": 3,                     # additional receivers that may follow hits while the main one keeps scanning
    "keep_running": True,               # keep scanning when no browser is open
    "wav_rate": 16000,                  # 16000 or 8000
    "ctcss": True,
    "stt": {"enabled": True, "backend": "whisper", "model": "small", "language": "auto", "min_conf": 0.0, "queue": 16,
            "allow_download": True, "prompt": DEFAULT_STT_PROMPT},
    "retention": {"days": 30, "max_gb": 2.0},
}


class ConfigError(ValueError):
    pass


def _num(d: dict, k: str, lo: float, hi: float, default):
    v = d.get(k, default)
    if v is None and default is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise ConfigError(f"{k} must be a number")
    if not lo <= v <= hi:
        raise ConfigError(f"{k} must be between {lo:g} and {hi:g}")
    return v


def clean_range(r: dict) -> dict:
    try:
        start, stop = float(r["start_hz"]), float(r.get("stop_hz", r["start_hz"]))
        step = float(r.get("step_hz") or 12500)
    except (KeyError, TypeError, ValueError):
        raise ConfigError("a range needs start_hz, stop_hz and step_hz")
    mode = str(r.get("mode", "nfm")).lower()
    if mode not in MODES:
        raise ConfigError(f"mode must be one of {MODES}")
    if stop < start:
        start, stop = stop, start
    if not (MIN_HZ <= start and stop <= MAX_HZ):
        raise ConfigError(f"frequencies must be within {MIN_HZ / 1e6:g}-{MAX_HZ / 1e6:g} MHz")
    if not 1000 <= step <= 1e6:
        raise ConfigError("step_hz must be between 1 kHz and 1 MHz")
    bw = float(r.get("bw_hz") or (DEFAULT_BW[mode] if mode != "nfm" else min(25000.0, max(step, 6250.0))))
    if not 2000 <= bw <= 300000:
        raise ConfigError("bw_hz must be between 2 kHz and 300 kHz")
    out = {"start_hz": int(round(start)), "stop_hz": int(round(stop)), "step_hz": int(round(step)), "mode": mode,
           "bw_hz": bw, "label": str(r.get("label", ""))[:60], "enabled": bool(r.get("enabled", True)),
           "priority": bool(r.get("priority", False)), "lockout": bool(r.get("lockout", False))}
    if r.get("id"):
        out["id"] = str(r["id"])[:30]
    if (out["stop_hz"] - out["start_hz"]) / out["step_hz"] + 1 > MAX_CHANNELS:
        raise ConfigError(f"a range may not have more than {MAX_CHANNELS} channels")
    return out


def clean_channel(c: dict) -> dict:
    try:
        f = float(c["freq_hz"])
    except (KeyError, TypeError, ValueError):
        raise ConfigError("a channel needs freq_hz")
    if not MIN_HZ <= f <= MAX_HZ:
        raise ConfigError(f"frequencies must be within {MIN_HZ / 1e6:g}-{MAX_HZ / 1e6:g} MHz")
    mode = str(c.get("mode", "nfm")).lower()
    if mode not in MODES:
        raise ConfigError(f"mode must be one of {MODES}")
    bw = float(c.get("bw_hz") or DEFAULT_BW[mode])
    if not 2000 <= bw <= 300000:
        raise ConfigError("bw_hz must be between 2 kHz and 300 kHz")
    return {"freq_hz": int(round(f)), "mode": mode, "bw_hz": bw, "label": str(c.get("label", ""))[:60],
            "priority": bool(c.get("priority", False)), "lockout": bool(c.get("lockout", False))}


def clean_config(update: dict, base: dict | None = None) -> dict:
    """Merge ``update`` into ``base`` (default: the defaults) and validate; raises `ConfigError`."""
    cfg = copy.deepcopy(base if base is not None else DEFAULT_CONFIG)
    if not isinstance(update, dict):
        raise ConfigError("JSON object expected")
    u = dict(update)
    if "scan_mode" in u:
        if u["scan_mode"] not in ("list", "discover"):
            raise ConfigError("scan_mode must be 'list' or 'discover'")
        cfg["scan_mode"] = u["scan_mode"]
    if "presets" in u:
        if not isinstance(u["presets"], dict):
            raise ConfigError("presets must be an object {id: true/false}")
        unknown = [k for k in u["presets"] if k not in PRESET_IDS]
        if unknown:
            raise ConfigError(f"unknown preset(s): {', '.join(map(str, unknown[:5]))}")
        cfg["presets"] = {k: bool(v) for k, v in u["presets"].items() if v}
    if "ranges" in u:
        if not isinstance(u["ranges"], list):
            raise ConfigError("ranges must be a list")
        cfg["ranges"] = [clean_range(r) for r in u["ranges"][:200]]
    if "channels" in u:
        if not isinstance(u["channels"], list):
            raise ConfigError("channels must be a list")
        cfg["channels"] = [clean_channel(c) for c in u["channels"][:MAX_CHANNELS]]
    if "lockout" in u:
        try:
            cfg["lockout"] = sorted({int(round(float(f))) for f in u["lockout"]})[:2000]
        except (TypeError, ValueError):
            raise ConfigError("lockout must be a list of frequencies (Hz)")
    for k in ("allow_wfm", "keep_running", "ctcss"):
        if k in u:
            cfg[k] = bool(u[k])
    nums = {"open_db": (3.0, 40.0), "close_db": (1.0, 40.0), "drop_db": (0.0, 40.0), "hang_s": (0.2, 60.0), "min_tx_s": (0.0, 30.0),
            "max_tx_s": (1.0, 3600.0), "priority_period_s": (0.5, 60.0), "temp_lockout_s": (0.0, 86400.0)}
    for k, (lo, hi) in nums.items():
        if k in u:
            cfg[k] = _num(u, k, lo, hi, cfg[k])
    if cfg["close_db"] > cfg["open_db"]:
        cfg["close_db"] = cfg["open_db"]
    if "sample_rate" in u:
        v = int(_num(u, "sample_rate", 250000, 3200000, cfg["sample_rate"]))
        cfg["sample_rate"] = rates.pick(v, (1024000, 1920000, 2048000, 2400000))
    if "gain" in u:
        cfg["gain"] = None if u["gain"] in (None, "", "auto") else _num(u, "gain", 0, 60, None)
    if "ppm" in u:
        cfg["ppm"] = int(_num(u, "ppm", -300, 300, 0))
    if "max_extra" in u:
        cfg["max_extra"] = int(_num(u, "max_extra", 0, 8, 3))
    if "wav_rate" in u:
        if int(u["wav_rate"]) not in (8000, 16000):
            raise ConfigError("wav_rate must be 8000 or 16000")
        cfg["wav_rate"] = int(u["wav_rate"])
    if "stt" in u:
        s = u["stt"]
        if not isinstance(s, dict):
            raise ConfigError("stt must be an object")
        st = cfg["stt"]
        if "enabled" in s:
            st["enabled"] = bool(s["enabled"])
        if "allow_download" in s:
            st["allow_download"] = bool(s["allow_download"])
        if "backend" in s:
            if s["backend"] not in ("whisper", "auto", "null", "fake"):      # null / fake: tests and demo only
                raise ConfigError("unknown stt backend")
            st["backend"] = s["backend"]
        if "model" in s:
            if not isinstance(s["model"], str) or not s["model"] or len(s["model"]) > 80:
                raise ConfigError("invalid model name")
            st["model"] = s["model"]
        if "prompt" in s:
            if not isinstance(s["prompt"], str) or len(s["prompt"]) > 600:
                raise ConfigError("stt prompt must be a text of at most 600 characters")
            st["prompt"] = s["prompt"].strip()
        if "language" in s:
            lang = str(s["language"]).strip().lower()
            if lang != "auto" and not (2 <= len(lang) <= 3 and lang.isalpha()):
                raise ConfigError("language must be 'auto' or an ISO code such as 'es'")
            st["language"] = lang
        if "min_conf" in s:
            st["min_conf"] = _num(s, "min_conf", 0.0, 1.0, 0.0)
        if "queue" in s:
            st["queue"] = int(_num(s, "queue", 1, 500, 16))
    if "retention" in u:
        r = u["retention"]
        if not isinstance(r, dict):
            raise ConfigError("retention must be an object")
        if "days" in r:
            cfg["retention"]["days"] = _num(r, "days", 0, 36500, 30)
        if "max_gb" in r:
            cfg["retention"]["max_gb"] = _num(r, "max_gb", 0, 10000, 2.0)
    return cfg


def expand(cfg: dict) -> list[Channel]:
    """The channel list of a configuration: enabled ranges and single channels, sorted, de-duplicated (a single channel
    overrides the range channel at the same frequency), lock-outs removed, WFM dropped unless allowed."""
    chans: dict[int, Channel] = {}
    for pid in PRESET_IDS:                                       # ready-made plans first: custom entries override them
        if cfg.get("presets", {}).get(pid):
            for ch in preset_channels(pid):
                chans[ch.freq_hz] = ch
    for r in cfg.get("ranges", []):
        if not r.get("enabled", True) or r.get("lockout"):
            continue
        n = int(round((r["stop_hz"] - r["start_hz"]) / r["step_hz"])) + 1
        for i in range(max(1, n)):
            f = int(r["start_hz"] + i * r["step_hz"])
            if f > r["stop_hz"] + 1:
                break
            chans[f] = Channel(f, r["mode"], float(r["bw_hz"]), r.get("label", ""), bool(r.get("priority")))
    for c in cfg.get("channels", []):
        if c.get("lockout"):
            chans.pop(int(c["freq_hz"]), None)                   # a locked-out single channel also removes the preset's one
            continue
        chans[int(c["freq_hz"])] = Channel(int(c["freq_hz"]), c["mode"], float(c["bw_hz"]), c.get("label", ""),
                                           bool(c.get("priority")))
    out = sorted(chans.values(), key=lambda c: c.freq_hz)
    if not cfg.get("allow_wfm"):
        out = [c for c in out if c.mode != "wfm"]
    return out[:MAX_CHANNELS]


def is_locked_out(freq_hz: float, lockout) -> bool:
    return any(abs(freq_hz - f) <= LOCKOUT_TOL_HZ for f in lockout)


def snap(freq_hz: float, step_hz: float, ref_hz: float = 0.0) -> float:
    """Nearest channel of a grid ``ref + k * step``."""
    return ref_hz + round((freq_hz - ref_hz) / step_hz) * step_hz
