"""From a design to numbers: impedance, SWR over frequency, gain, patterns, matching advice, tuning and suitability."""
from __future__ import annotations

import json
import math
from functools import lru_cache

import numpy as np

from .designs import MATERIALS, PRESETS, TYPES, normalise
from .mom import C0, Wires

PI = math.pi
SWEEP_POINTS = 17                                                         # simulated; the curve between them is a rational fit
CURVE_POINTS = 97
STEP = 3                                                                  # degrees between pattern points
GRID_TH = np.radians(np.arange(0, 181, 5))[:, None]
GRID_PH = np.radians(np.arange(0, 360, 5))[None]


def swr(z, z0) -> np.ndarray:
    g = np.abs((np.asarray(z) - z0) / (np.asarray(z) + z0))
    return (1 + g) / np.maximum(1 - g, 1e-4)


def rational(x, y, xx, tol=1e-5):
    """Values at ``xx`` of a rational fit of the samples ``y(x)`` (AAA algorithm: Nakatsukasa, Sete and Trefethen, 2018).

    An antenna impedance is a smooth function with a few poles, so this follows narrow resonances that fall between samples."""
    x, y, xx = np.asarray(x, float), np.asarray(y, complex), np.asarray(xx, float)
    mid, half = (x[0] + x[-1]) / 2, (x[-1] - x[0]) / 2
    x, xx = (x - mid) / half, (xx - mid) / half
    left, sup, fit = np.ones(len(x), bool), [], np.full(len(x), y.mean())
    for _ in range(len(x) // 2):
        k = int(np.argmax(np.where(left, abs(y - fit), -1)))
        sup.append(k)
        left[k] = False
        C = 1 / (x[left][:, None] - x[sup][None])
        w = np.linalg.svd((y[left][:, None] - y[sup][None]) * C)[2][-1].conj()
        fit = y.copy()
        fit[left] = (C @ (w * y[sup])) / (C @ w)
        if abs(y - fit).max() < tol * abs(y).max():
            break
    d = xx[:, None] - x[sup][None]
    hit = abs(d) < 1e-12
    C = 1 / np.where(hit, 1, d)
    out = (C @ (w * y[sup])) / (C @ w)
    on = hit.any(1)
    out[on] = y[sup][hit[on].argmax(1)]
    return out


def _db(x):
    return 10 * np.log10(np.maximum(x, 1e-6))


def _r(x, n=2):
    """JSON-friendly rounding."""
    if isinstance(x, np.ndarray):
        return [round(float(v), n) for v in x]
    return round(float(x), n)


class Model:
    """A design plus its thin-wire model, placed as the user asked (height, vertical mounting)."""

    def __init__(self, kind: str, freq_hz: float, p: dict) -> None:
        self.f, self.lam = freq_hz, C0 / freq_hz
        self.p = p
        self.D = TYPES[kind][1](p, self.lam, freq_hz)
        self.w = None
        if self.D.est is not None:
            return
        wires = [(np.asarray(pts, float), r) for pts, r in self.D.wires]
        if self.D.rotate:
            wires = [(np.stack([q[:, 0], -q[:, 2], q[:, 1]], -1), r) for q, r in wires]
        ground = self.D.screen
        if p.get("env") == "perfect ground" and not self.D.screen:
            low = min(q[:, 2].min() for q, _ in wires)
            wires = [(q + [0, 0, p["height_m"] - low], r) for q, r in wires]
            ground = True
            if p["height_m"] > 12 * self.lam:
                raise ValueError(f"the ground model is limited to heights of 12 wavelengths ({12 * self.lam:.1f} m here)")
        total = sum(float(np.linalg.norm(np.diff(q, axis=0), axis=1).sum()) for q, _ in wires)
        self.seg = max(self.D.seg * self.lam, total / 170)
        self.w = Wires(wires, self.D.ports, self.seg, ground, MATERIALS[p.get("material", "copper")])

    def series(self) -> float:
        """Inductance of the loading coil that cancels the reactance at the design frequency (5/8 wave), H."""
        if not getattr(self.D, "coil", False):
            return 0.0
        if not hasattr(self, "_coil"):
            self._coil = 0.0
            x = self.at(self.f)[0].imag
            self._coil = max(0.0, -x / (2 * PI * self.f))
        return self._coil

    def at(self, f: float):
        """(input impedance, basis currents, input power)."""
        Y, cur = self.w.solve(f)
        if self.D.excite is None:
            v, i = np.ones(1, complex), Y[0, 0]
        else:
            v, i = self.D.excite(Y, f)
        z = 1 / i + 2j * PI * f * self.series()
        power = 0.5 * float(np.real(np.conj(v) @ (Y @ v)))                 # accepted by the wires (line losses are not in it)
        self.p_in = 0.5 * float(np.real(i))
        return complex(z), cur @ v, power


def _tune1(kind, f, p):
    """Trim for zero reactance (secant)."""
    def x(t):
        return Model(kind, f, {**p, "trim": t}).at(f)[0].imag
    a = p["trim"] or 1.0
    fa = x(a)
    b = min(1.5, max(0.6, a * (1.01 if fa < 0 else 0.99)))
    fb = x(b)
    for _ in range(8):
        if abs(fb) < 0.2 or fb == fa:
            break
        step = -fb * (b - a) / (fb - fa)
        a, fa = b, fb
        b = min(1.5, max(0.6, b + max(-0.06, min(0.06, step))))
        fb = x(b)
    if abs(fb) > 2:
        raise ValueError("no resonance found near this length")
    return {"trim": round(b, 5)}


def _tune_tap(kind, f, p):
    """Length and tap of a J-pole for 50 ohm: damped Newton on the reflection coefficient."""
    def g(v):
        z = Model(kind, f, {**p, "trim": v[0], "tap_pct": v[1]}).at(f)[0]
        r = (z - 50) / (z + 50)
        return np.array([r.real, r.imag])
    best = None
    for t0, tap in ((p["trim"] or 1.0, p["tap_pct"]), (1.0, 12.0), (0.96, 8.0), (1.02, 20.0)):
        v = np.array([t0, tap])
        e = g(v)
        for _ in range(7):
            if np.hypot(*e) < 0.01:
                break
            d = np.array([0.002, 0.2])
            J = np.stack([(g(v + [d[0], 0]) - e) / d[0], (g(v + [0, d[1]]) - e) / d[1]], 1)
            try:
                s = -np.linalg.solve(J, e)
            except np.linalg.LinAlgError:
                break
            s *= min(1.0, 0.03 / max(abs(s[0]), 1e-9), 5 / max(abs(s[1]), 1e-9))
            v = np.clip(v + s, [0.6, 2], [1.5, 60])
            e = g(v)
        if best is None or np.hypot(*e) < best[0]:
            best = (float(np.hypot(*e)), v)
        if best[0] < 0.05:
            break
    if best[0] > 0.2:
        raise ValueError("no 50 ohm match found with this spacing and diameter")
    return {"trim": round(float(best[1][0]), 5), "tap_pct": round(float(best[1][1]), 3)}


def tune(kind: str, f: float, p: dict) -> dict:
    how = TYPES[kind][3]
    if how is None:
        raise ValueError("this type has no resonant length to tune")
    return (_tune1 if how == "tune" else _tune_tap)(kind, f, p)


# ---------------------------------------------------------------- matching
def matching(z: complex, z0: float, f: float, balanced: bool, tuned: bool) -> dict:
    s = float(swr(z, z0))
    g2 = ((s - 1) / (s + 1)) ** 2
    lam = C0 / f
    out = {"z0": z0, "swr": _r(s), "mismatch_db": _r(-10 * math.log10(max(1 - g2, 1e-6))), "steps": []}
    st = out["steps"]
    w = 2 * PI * f
    if s <= 1.5:
        st.append("Direct connection is fine.")
    else:
        if abs(z.imag) > 0.25 * z.real:
            if tuned:
                part = f"{-z.imag / w * 1e9:.0f} nH" if z.imag < 0 else f"{1e12 / (w * z.imag):.1f} pF"
                st.append(f"Cancel the reactance ({z.imag:+.0f} Ω) first: use Tune, or {part} in series.")
            else:
                part = f"{-z.imag / w * 1e9:.0f} nH" if z.imag < 0 else f"{1e12 / (w * z.imag):.1f} pF"
                st.append(f"Cancel the reactance ({z.imag:+.0f} Ω) with {part} in series.")
        zc = math.sqrt(z.real * z0)
        if float(swr(z.real, z0)) > 1.3:
            common = {25: "two 50 Ω cables in parallel", 37.5: "two 75 Ω cables in parallel", 50: "50 Ω coax", 62: "RG-62 needs 93 Ω", 75: "75 Ω coax", 93: "RG-62, 93 Ω coax",
                      112: "50 + 62 Ω line", 150: "two 75 Ω cables in series"}
            common = {k: v for k, v in common.items() if k not in (62, 112)}
            near = min(common, key=lambda c: abs(math.log(c / zc)))
            got = float(swr(near * near / z.real, z0))
            txt = f"Quarter-wave section of {zc:.0f} Ω: {250 * lam * 0.66:.0f} mm of solid-dielectric coax (velocity factor 0.66) or {250 * lam * 0.82:.0f} mm of foam (0.82)."
            if got < s - 0.1:
                txt += f" Nearest common one: {common[near]}, which gives SWR {got:.1f}."
            st.append(txt)
            for n in (4, 6, 9):
                if float(swr(z.real / n, z0)) < min(1.6, s - 0.3):
                    st.append(f"Or a {n}:1 balun (SWR {float(swr(z.real / n, z0)):.1f}).")
                    break
    if balanced:
        st.append("The antenna is balanced: use a balun or a choke at the feed point.")
    loss = out["mismatch_db"]
    if s > 1.5:
        st.append(f"Left as it is, reception loses about {loss:.1f} dB" + (": often acceptable for listening." if loss < 1.5 else "."))
    return out


BALANCED = {"dipole", "vdipole", "folded", "yagi", "moxon", "loop", "turnstile", "qfh", "jpole", "slimjim"}


# ---------------------------------------------------------------- patterns
def _cuts(power, kind_ground, sky):
    """Elevation and azimuth cuts.  ``power(theta, phi)`` -> dict of linear gains with "t" (total) and maybe "r", "l"."""
    g = power(GRID_TH, GRID_PH)["t"]
    up = np.cos(GRID_TH) >= -1e-9
    top = g.max()
    near = g >= top * 10 ** -0.015                                        # 0.15 dB: the numerical and the constructive asymmetry
    cand = np.argwhere(near & up if (near & up).any() else near)
    # among equal directions prefer the zenith for antennas that look up, otherwise the horizon, then azimuth 0
    el = 90 - np.degrees(GRID_TH[:, 0])
    i, j = min(cand, key=lambda c: (round(90 - el[c[0]] if sky else abs(el[c[0]])), -round(float(_db(g[c[0], c[1]])), 1), min(c[1], 72 - c[1])))
    th, ph = np.radians(np.arange(-4, 5) + 90 - el[i])[:, None], np.radians(np.arange(-4, 5) + 5.0 * j)[None]
    fine = power(np.clip(th, 0, PI), ph)["t"]
    if fine.max() > top * 1.0005:
        a, b = np.unravel_index(int(np.argmax(fine)), fine.shape)
        t0, p0 = float(np.clip(th, 0, PI)[a, 0]), float(ph[0, b])
        gmax = float(fine.max())
    else:
        t0, p0, gmax = float(GRID_TH[i, 0]), float(GRID_PH[0, j]), float(g[i, j])
    gmax = max(gmax, float(top))
    if t0 < math.radians(1.5):
        t0, p0 = 0.0, 0.0
    e = np.radians(np.arange(0, 360, STEP))
    x, z = np.cos(e), np.sin(e)
    cut_el = power(np.arccos(np.clip(z, -1, 1)), np.where(x >= 0, p0, p0 + PI))
    elev = 90 - math.degrees(t0)
    az_el = elev if elev <= 60 else (0.0 if not kind_ground else 20.0)
    cut_az = power(np.full(e.shape, math.radians(90 - az_el)), e)
    return t0, p0, gmax, elev, az_el, cut_el, cut_az


def _beam(cut, peak_i, down=2.0):
    """Width in degrees between the half-power points around index ``peak_i`` of a closed cut; None when there are none."""
    n, lim = len(cut), cut[peak_i] / down
    w = 0.0
    for s in (1, -1):
        for k in range(1, n // 2 + 1):
            v = cut[(peak_i + s * k) % n]
            if v < lim:
                u = cut[(peak_i + s * (k - 1)) % n]
                w += (k - 1 + (u - lim) / max(u - v, 1e-12)) * STEP
                break
        else:
            return None
    return w


# ---------------------------------------------------------------- the whole result
def _interp_band(fs, z, f0, z0, limit):
    """Contiguous band around f0 with SWR <= limit: (lo, hi, open_lo, open_hi) or None."""
    ff = np.unique(np.append(np.linspace(fs[0], fs[-1], 801), f0))
    s = swr(np.interp(ff, fs, z.real) + 1j * np.interp(ff, fs, z.imag), z0)
    i = int(np.argmin(abs(ff - f0)))
    if s[i] > limit:
        return None
    a = b = i
    while a > 0 and s[a - 1] <= limit:
        a -= 1
    while b < len(ff) - 1 and s[b + 1] <= limit:
        b += 1
    return float(ff[a]), float(ff[b]), a == 0, b == len(ff) - 1


def analyse(kind: str, freq_hz: float, params: dict | None = None, want_tune: bool = False, preset: str | None = None) -> dict:
    p, auto = normalise(kind, freq_hz, params)
    f, lam = float(freq_hz), C0 / freq_hz
    tuned = {}
    if want_tune or (kind == "yagi" and "trim" in auto):
        tuned = tune(kind, f, p)
        p.update(tuned)
        if want_tune:
            auto = [a for a in auto if a not in tuned]
    m = Model(kind, f, p)
    D = m.D
    warnings = list(D.warnings)
    quality = None
    if D.est is None:
        z, cur, power = m.at(f)
        p_in = m.p_in
        xs = np.linspace(f * D.span[0], f * D.span[1], SWEEP_POINTS)
        fs = np.linspace(xs[0], xs[-1], CURVE_POINTS)
        zs = rational(xs, [m.at(x)[0] for x in xs], fs)
        m.w.matrix(f)                                                     # restores the loss terms of the design frequency
        rad, lost = m.w.radiated(cur, f), m.w.loss_power(cur)
        eff = rad / p_in
        quality = {"segments": m.w.S, "power_balance": _r((rad + lost) / power, 4)}
        if abs(quality["power_balance"] - 1) > 0.03:
            warnings.append("The model does not conserve power well here (wires too close or too thick): treat the numbers as rough.")

        def power_at(th, ph):
            et, ep = m.w.far(cur, f, th, ph)
            k = 4 * PI / p_in
            return {"t": k * (abs(et) ** 2 + abs(ep) ** 2), "r": k * abs(et + 1j * ep) ** 2 / 2, "l": k * abs(et - 1j * ep) ** 2 / 2,
                    "v": k * abs(et) ** 2, "h": k * abs(ep) ** 2}
        coil = m.series()
        if coil:
            D.dims.insert(1, ("Series coil", None, coil_hint(coil, p["d_mm"], lam), f"{coil * 1e9:.0f} nH"))
        ground = m.w.ground
    else:
        e = D.est
        z, eff, coil = e["z"], e["eff"], 0
        q = e["q"]
        if q:
            half = min(0.12, 3 / q)
            fs = np.linspace(f * (1 - half), f * (1 + half), 61)
            zs = z.real / (1 + 1j * q * (fs / f - f / fs)) if kind == "patch" else z.real * (1 + 1j * q * (fs / f - f / fs))
        else:
            fs = zs = None

        def power_at(th, ph):
            return {"t": e["pattern"](np.asarray(th, float), np.asarray(ph, float)) * np.ones(np.broadcast(th, ph).shape)}
        ground = kind == "patch"
    circ = D.pol in ("RHCP", "LHCP")
    t0, p0, gmax, elev, az_el, cut_el, cut_az = _cuts(power_at, ground, circ or kind in ("vdipole", "patch"))
    peak = power_at(np.array([t0]), np.array([p0]))
    gain = float(_db(gmax))
    if D.est is not None:
        gain = e["gain"]
    ax = None
    pol = {"RHCP": "right-hand circular", "LHCP": "left-hand circular"}.get(D.pol)
    if D.est is None:
        a, b = math.sqrt(peak["r"][0]), math.sqrt(peak["l"][0])
        ax = 20 * math.log10((a + b) / max(abs(a - b), 1e-3 * (a + b)))
        if not circ:
            pol = "vertical" if (p.get("mount") == "vertical" or kind in ("gp", "five8", "jpole", "slimjim", "collinear")) else "horizontal"
    elif pol is None:
        pol = {"discone": "vertical", "smallloop": "vertical (loop standing up)"}.get(kind, "linear")
    # front-to-back: opposite direction, only for antennas that beam along the horizon
    fb = None
    if abs(elev) < 30 and not ground:
        back = float(power_at(np.array([PI - t0]), np.array([p0 + PI]))["t"][0])
        fb = gain - float(_db(back))
    i_el, i_az = int(round(elev / STEP)) % (360 // STEP), int(round(math.degrees(p0) / STEP)) % (360 // STEP)
    bw_el, bw_az = _beam(cut_el["t"], i_el), _beam(cut_az["t"], i_az) if elev <= 60 else None
    # bandwidth
    bands = {"matched": None, "50": None, "75": None}
    if fs is not None:
        for name, ref in (("matched", max(1.0, z.real)), ("50", 50.0), ("75", 75.0)):
            for lim in (2.0, 3.0):
                b = _interp_band(fs, zs, f, ref, lim)
                if b:
                    bands[name] = bands[name] or {}
                    bands[name][str(int(lim))] = [_r(b[0], 0), _r(b[1], 0), b[2], b[3]]
    if D.band:
        bands = {k: {"2": [D.band[0], D.band[1], False, False]} for k in bands}
    use = (bands["matched"] or {}).get("3") or (bands["matched"] or {}).get("2")
    # gain averaged over azimuth at some elevations: what counts for satellites and for omnidirectional use
    els = [0, 10, 30, 60, 90]
    az = np.radians(np.arange(0, 360, 15))[None]
    lv = power_at(np.radians(90 - np.array(els, float))[:, None], az)
    cover = []
    for i, x in enumerate(els):
        row = {"el": x, "avg": _r(_db(lv["t"][i].mean())), "min": _r(_db(lv["t"][i].min())), "max": _r(_db(lv["t"][i].max()))}
        if "r" in lv:
            row["rhcp"] = _r(_db(lv["r"][i].mean()))
        cover.append(row)
    cuts = {"step": STEP, "el": _r(_db(cut_el["t"])), "az": _r(_db(cut_az["t"])), "az_el": _r(az_el, 0), "el_az": _r(math.degrees(p0) % 360, 0)}
    if circ and "r" in cut_el:
        co, cx = ("r", "l") if D.pol == "RHCP" else ("l", "r")
        cuts.update(el_co=_r(_db(cut_el[co])), el_cx=_r(_db(cut_el[cx])), az_co=_r(_db(cut_az[co])), az_cx=_r(_db(cut_az[cx])))
    tunable = TYPES[kind][3] is not None
    res = {"type": kind, "title": TYPES[kind][0], "freq_hz": f, "wavelength_mm": _r(lam * 1000, 1), "params": p, "auto": auto, "tuned": tuned if want_tune else {},
           "method": "estimate" if D.est is not None else "simulated", "z": [_r(z.real, 1), _r(z.imag, 1)] if kind != "discone" else [50.0, 0.0],
           "gain_dbi": _r(gain), "efficiency": _r(min(eff, 1.0), 4), "peak_el": _r(elev, 0), "peak_az": _r(math.degrees(p0) % 360, 0),
           "polarisation": pol, "axial_ratio_db": _r(ax, 1) if circ and ax is not None else None,
           "front_back_db": _r(fb, 1) if fb is not None and fb > 0.5 else None,
           "beam_el": None if bw_el is None else _r(bw_el, 0), "beam_az": None if bw_az is None else _r(bw_az, 0),
           "sweep": None if fs is None else {"f": _r(fs, 0), "r": _r(zs.real, 2), "x": _r(zs.imag, 2)}, "bands": bands,
           "usable_hz": use[:2] if use else None, "cover": cover, "pattern": cuts,
           "dims": [{"label": a, "mm": None if b is None else _r(b * 1000, 2 if lam < 0.5 else 1), "note": c, "text": t} for a, b, c, t in D.dims],
           "drawing": _drawing(D, kind), "match": [matching(z, z0, f, kind in BALANCED, tunable) for z0 in (50.0, 75.0)],
           "notes": D.notes, "warnings": warnings, "ground": bool(ground), "quality": quality}
    res["suitability"] = suitability(res, preset, circ, D.pol)
    return res


def coil_hint(ind: float, d_mm: float, lam: float) -> str:
    """Turns of an air coil (Wheeler) with about 1/60 of a wavelength of diameter and a pitch of two wire diameters."""
    dia = max(5.0, min(25.0, lam * 1000 / 100))
    wire = min(d_mm, 2.0)
    r = dia / 20                                                          # cm
    n = 1.0
    for _ in range(40):
        length = max(n * 2 * wire / 10, 0.05)
        n = math.sqrt(ind * 1e6 * (9 * r + 10 * length) / (0.394 * r * r))
    return f"for example {n:.1f} turns of {wire:g} mm wire, Ø {dia:.0f} mm, {n * 2 * wire:.0f} mm long"


def _drawing(D, kind) -> dict:
    ax = {"yz": (1, 2), "xz": (0, 2), "xy": (0, 1)}[D.view]

    def pr(q):
        return [round(float(q[ax[0]]) * 1000, 2), round(float(q[ax[1]]) * 1000, 2)]
    lines = [{"pts": [pr(q) for q in pts], "cls": cls} for pts, cls in D.extra]
    lines += [{"pts": [pr(q) for q in pts], "cls": "wire"} for pts, _ in D.wires] if D.est is None else []
    feeds = [pr(D.wires[w][0][v]) for w, v in D.ports[:1]] if D.est is None else []
    return {"lines": lines, "feeds": feeds, "marks": [[pr(a), pr(b), t] for a, b, t in D.marks], "texts": [[pr(a), t] for a, t in D.texts],
            "view": {"yz": "front view", "xz": "side view", "xy": "top view"}[D.view]}


def suitability(r: dict, preset: str | None, circ: bool, pol: str) -> dict | None:
    """Good / fair / poor for a preset, with the reasons."""
    s = next((x for x in PRESETS if x[0] == preset), None)
    if s is None:
        return None
    _, title, _, lo, hi, want, cover = s
    score, why = 0, []
    if want == "R":
        if pol == "RHCP":
            why.append("Right-hand circular polarisation, like these satellites.")
        elif circ:
            score += 3
            why.append("Wrong hand of circular polarisation: 10-20 dB of loss.")
        else:
            score += 1
            why.append("Linear polarisation loses 3 dB on circularly polarised satellites.")
    elif want == "V":
        if circ:
            score += 1
            why.append("Circular polarisation loses 3 dB on vertical signals.")
        elif not r["polarisation"].startswith("vertical"):
            score += 2
            why.append("These signals are vertically polarised: mount it vertically (up to 20 dB of difference in line of sight).")
        else:
            why.append("Vertical polarisation, as these signals use.")
    c = {x["el"]: x for x in r["cover"]}
    if cover in ("sky", "both"):
        key = "rhcp" if want == "R" and "rhcp" in c[30] else "avg"
        low = min(c[e][key] for e in (30, 60))
        if r["gain_dbi"] > 9.5:
            score += 1
            why.append("Directional: it has to follow the satellite.")
        elif min(low, c[90][key]) < -8:
            score += 1
            why.append("It has a deep null in part of the sky.")
        else:
            why.append("Good coverage of the sky.")
    if cover in ("horizon", "both"):
        lowest = 10 if r["ground"] else 0
        if c[lowest]["max"] < -5:
            score += 2
            why.append("Little gain toward the horizon.")
        elif c[lowest]["max"] - c[lowest]["min"] > 8:
            if cover == "horizon":
                why.append("Directional: point it at the station, or choose an omnidirectional type for all directions.")
        else:
            why.append("Receives from all directions around the horizon.")
    use = r["usable_hz"]
    if use is None:
        score += 1
        why.append("Not resonant at the target: tune it.")
    elif use[0] > lo * 1.0001 or use[1] < hi * 0.9999:
        miss = use[1] - use[0] < 0.4 * (hi - lo)
        score += 1 if miss else 0
        why.append(f"Its usable bandwidth ({(use[1] - use[0]) / 1e6:.3g} MHz) is narrower than the band ({(hi - lo) / 1e6:.3g} MHz)"
                   + ("." if miss else ", with somewhat more loss at the edges."))
    else:
        why.append("Covers the whole band.")
    return {"preset": title, "rating": ("good", "fair", "poor")[min(score, 2)], "reasons": why}


@lru_cache(64)
def _cached(key: str) -> str:
    kind, f, params, tune_, preset = json.loads(key)
    return json.dumps(analyse(kind, f, params, tune_, preset))


def analyse_json(kind, f, params, want_tune=False, preset=None) -> str:
    return _cached(json.dumps([kind, f, params, bool(want_tune), preset], sort_keys=True))
