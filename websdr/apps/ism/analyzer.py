"""Pulse analyzer: clustering of pulse/gap widths, modulation guess and bit extraction for unknown signals.

Modelled on the guess logic of rtl_433's pulse_analyzer (not a port): widths are clustered, the clusters that carry
data are told apart from sync/reset gaps by how often they occur, and the pattern of (pulse clusters, gap clusters)
suggests PWM, PPM, Manchester or NRZ (PCM).  The guess is a heuristic, the UI shows the evidence (histogram).
"""
from __future__ import annotations

import numpy as np

from .pulses import (PulseTrain, row_bin, row_hex, slice_manchester_zerobit, slice_pcm, slice_ppm, slice_pwm)


def clusters(values, rel: float = 0.22, min_abs: float = 25.0) -> list[dict]:
    """Single-linkage clustering of 1-D widths (us): a new cluster starts when the step exceeds max(min_abs, rel*prev)."""
    v = np.sort(np.asarray(values, dtype=np.float64))
    if not len(v):
        return []
    groups: list[list[float]] = [[float(v[0])]]
    for x in v[1:]:
        if x - groups[-1][-1] > max(min_abs, rel * groups[-1][-1]):
            groups.append([float(x)])
        else:
            groups[-1].append(float(x))
    return [{"center": float(np.median(g)), "min": float(g[0]), "max": float(g[-1]), "count": len(g)} for g in groups]


def _data_clusters(cl: list[dict], total: int) -> list[dict]:
    if not cl:
        return []
    keep = [c for c in cl if c["count"] >= max(2, 0.10 * total)]
    return keep or [max(cl, key=lambda c: c["count"])]


def _ratio_ok(a: float, b: float, lo: float, hi: float) -> bool:
    return a > 0 and lo <= b / a <= hi


def histogram(values, bin_us: float = 20.0, max_us: float = 6000.0) -> list[list[float]]:
    v = np.asarray(values, dtype=np.float64)
    v = v[(v > 0) & (v < max_us)]
    if not len(v):
        return []
    h, edges = np.histogram(v, bins=np.arange(0, max_us + bin_us, bin_us))
    return [[float(edges[i]), int(h[i])] for i in range(len(h)) if h[i]]


def analyze(tr: PulseTrain | None) -> dict:
    """Return {"modulation","short","long","reset","bit_us","pulse_clusters","gap_clusters","rows":[{"n","hex","bin"}],...}."""
    out = {"modulation": "unknown", "short": None, "long": None, "reset": None, "bit_us": None,
           "pulse_clusters": [], "gap_clusters": [], "rows": [], "n_pulses": 0, "confidence": 0.0}
    if tr is None or len(tr) < 4:
        return out
    p = tr.pulses
    g = tr.gaps[:-1]
    out["n_pulses"] = int(len(p))
    ma = 30.0 if tr.fsk else 25.0
    pc, gc = clusters(p, min_abs=ma), clusters(g, min_abs=ma)
    out["pulse_clusters"], out["gap_clusters"] = pc, gc
    pd, gd = _data_clusters(pc, len(p)), _data_clusters(gc, len(g))
    data_gap_max = max((c["max"] for c in gd), default=0.0)
    seps = [c for c in gc if c not in gd and c["center"] > data_gap_max]
    reset = min((c["min"] for c in seps), default=data_gap_max * 1.6) * 0.9
    gap_limit = data_gap_max * 1.4
    out["reset"] = round(float(reset), 1)
    allc = [c["center"] for c in pc + gc if c["count"] >= 2]
    mod, short, long_, bit = "unknown", None, None, None
    unit = min(allc) if allc else 0.0
    multiples = [c["center"] / unit for c in (pd + gd)] if unit > 0 else []
    nclu = len(pd) + len(gd)
    pcm_like = (unit > 0 and len(pc) + len(gc) >= 4 and all(abs(m - round(m)) < 0.22 for m in multiples)
                and max(multiples, default=0) >= 2.5)
    if tr.fsk and pcm_like or (pcm_like and len(pd) >= 3):
        mod, bit = "PCM (NRZ)", unit
    elif len(pd) == 2 and len(gd) == 1:
        mod, short, long_ = "PWM", pd[0]["center"], pd[1]["center"]
    elif len(pd) == 1 and len(gd) == 2:
        mod, short, long_ = "PPM", gd[0]["center"], gd[1]["center"]
    elif len(pd) == 2 and len(gd) == 2:
        if (_ratio_ok(pd[0]["center"], pd[1]["center"], 1.6, 2.5) and _ratio_ok(gd[0]["center"], gd[1]["center"], 1.6, 2.5)
                and abs(pd[0]["center"] - gd[0]["center"]) < 0.35 * pd[0]["center"]):
            mod, short = "Manchester", min(pd[0]["center"], gd[0]["center"])
        else:
            mod, short, long_ = "PWM (fixed period)", pd[0]["center"], pd[1]["center"]
    elif len(pd) == 1 and len(gd) == 1 and pcm_like:
        mod, bit = "PCM (NRZ)", unit
    elif len(pd) == 1 and len(gd) == 1:
        mod, bit = "carrier / single width", pd[0]["center"]
    out["modulation"] = mod
    out["short"] = None if short is None else round(float(short), 1)
    out["long"] = None if long_ is None else round(float(long_), 1)
    out["bit_us"] = None if bit is None else round(float(bit), 1)
    rows: list[list[int]] = []
    if mod.startswith("PWM"):
        rows = slice_pwm(tr, short, long_, gap_limit=gap_limit, reset=reset)
    elif mod == "PPM":
        rows = slice_ppm(tr, short, long_, gap_limit=gap_limit, reset=reset)
    elif mod == "Manchester":
        rows = slice_manchester_zerobit(tr, short * 0.9, reset)
    elif mod.startswith("PCM"):
        rows = slice_pcm(tr, bit)
    out["rows"] = [{"n": len(r), "hex": row_hex(r), "bin": row_bin(r)} for r in rows[:40]]
    out["confidence"] = 0.0 if mod == "unknown" else min(1.0, 0.4 + 0.12 * len(rows))
    return out
