"""Parametric antenna designs: dimensions, thin-wire model (see ``mom``) or closed formulas, construction notes, suitability.

Each design is a function ``(p, lam, f) -> Design`` in a frame where the drawing is made; vertical variants are rotated afterwards.
Types with ``wires`` are computed by the method of moments; the others are marked "estimate".

Where the design rules come from
  Yagi, NBS      P. P. Viezbicke, "Yagi Antenna Design", NBS Technical Note 688 (1976), table 1 (d = 0.0085 wavelengths).  For 3
                 elements table 1 prints a director of 0.424, but figure 9 (curve A) of the same note plots 0.442 and only that one
                 gives the 7.1 dBd of the table: 0.442 is used.  Other diameters: directors keep their self-reactance (computed; within
                 0.009 wavelengths of figure 9 up to d = 0.02), the reflector follows the slope of figure 9.
  Yagi, DL6WU    spacings and director lengths (curve d = 0.002 wavelengths) of G. Hoch, DL6WU, as given in Rothammel's Antennenbuch,
                 11th ed., pp. 441-444, in the polynomial form of the changpuak.ch / hbend1li yagi_calc script; same diameter rule.
  Boom           DL6WU: 2 (12.5975 - 114.5 B) B^2 wavelengths for elements in contact through a metal boom of B wavelengths, half of
                 it for insulated ones through the boom (common practice), as quoted by DK7ZB.
  Moxon          L. B. Cebik W4RNL, "Designing Moxon Rectangles by Equation and by Model" (regression on the wire diameter).
  QFH            J. Coppens ON6JC calculator: loops of 1.026 and 0.975 compensated wavelengths, his table against wire diameter
                 (in mm at 137.5 MHz; scaled with the wavelength here).
  Helix          J. D. Kraus, "Antennas": circumference ~1 wavelength, pitch 12-14 degrees, 140 C/lambda ohm.
  Patch          C. A. Balanis, "Antenna Theory", ch. 14 (transmission-line model, inset feed, corner truncation); bandwidth after
                 Jackson and Alexopoulos.
  Small loop     Balanis ch. 5 (31171 (A/lambda^2)^2 ohm), Grover's round-loop inductance.
  Discone        ARRL Antenna Book proportions (slant 0.25 wavelengths, disc 0.7 of the cone base, 60 degree cone).
  J-pole, slim jim, collinear: textbook quarter / half-wave sections; the tap and the lengths are then tuned with the model.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

from .mom import C0, MU0, MomError, Wires
from .station import COAX, coax_db

MATERIALS = {"copper": 5.8e7, "aluminium": 3.5e7, "brass": 1.5e7, "steel": 1.4e6}         # stainless steel, non-magnetic
PI = math.pi


@dataclass
class Design:
    dims: list = field(default_factory=list)              # (label, metres or None, note, text)
    wires: list = field(default_factory=list)             # [(points, radius)]
    ports: list = field(default_factory=lambda: [(0, 1)])
    excite: object = None                                 # f(Y, freq) -> (port voltages, input current)
    pol: str = "linear"
    view: str = "yz"
    marks: list = field(default_factory=list)             # (A, B, label) dimension lines
    texts: list = field(default_factory=list)             # (point, text)
    extra: list = field(default_factory=list)             # (points, css class) drawn but not simulated
    notes: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    screen: bool = False                                  # a metal plane at z = 0 is part of the design
    rotate: bool = False                                  # stand it up: y -> z
    span: tuple = (0.88, 1.12)
    est: dict | None = None                               # closed-form results: z, q or None, gain, pattern(theta, phi) in linear gain
    seg: float = 1 / 30
    band: tuple | None = None                             # usable band known by construction, Hz


def _n(label, default, lo, hi, unit="", step=None, help=""):
    return {"kind": "num", "label": label, "default": default, "min": lo, "max": hi, "unit": unit, "step": step, "help": help}


def _i(label, default, lo, hi, help=""):
    return {**_n(label, default, lo, hi, "", 1, help), "kind": "int"}


def _c(label, default, options, help=""):
    return {"kind": "choice", "label": label, "default": default, "options": options, "help": help}


# ---- shared parameters
D_MM = _n("Conductor diameter", None, 0.05, 60, "mm", 0.1, "Blank: a usual size for the band")
VF = _n("Insulation factor", 1.0, 0.8, 1.0, "", 0.01, "Bare wire 1.00; PVC-insulated wire about 0.95-0.98")
MAT = _c("Material", "copper", list(MATERIALS))
TRIM = _n("Length trim", None, 0.6, 1.5, "×", 0.001, "Multiplies the resonant length. “Tune” fills it in")
ENV = _c("Surroundings", "free space", ["free space", "perfect ground"], "Perfect ground: a flat, perfectly conducting plane under the antenna")
HEIGHT = _n("Height above ground", 2.0, 0.01, 100, "m", 0.1, "Only with perfect ground (to the lowest part of the antenna)")
ORIENT = _c("Mounted", "horizontal", ["horizontal", "vertical"])
WIRE = {"d_mm": D_MM, "vf": VF, "material": MAT, "trim": TRIM, "env": ENV, "height_m": HEIGHT}
NOTRIM = {k: v for k, v in WIRE.items() if k != "trim"}


def _wire_d(lam):
    """Default conductor: 4 mm at VHF, thinner higher up, 2 mm wire on HF."""
    return min(4.0, max(0.5, round(lam * 1000 * 0.004, 1))) if lam < 8 else 2.0


def _mm(x):
    return x * 1000


def _cap(p):
    return p["trim"] if p.get("trim") else 1.0


@lru_cache(4096)
def _self_x(length, d):
    """Self-reactance of a centre-fed dipole, both in wavelengths."""
    m = Wires([([[0, 0, -length / 2], [0, 0, 0], [0, 0, length / 2]], d / 2)], [(0, 1)], max(0.026, 2.05 * d / 2))
    return float((1 / m.solve(C0)[0][0, 0]).imag)


@lru_cache(4096)
def same_reactance(length, d_ref, d):
    """Length of an element of diameter ``d`` with the reactance of one of ``length`` and ``d_ref`` (all in wavelengths)."""
    want, a, b = _self_x(length, d_ref), length, length * 0.985
    fa, fb = _self_x(a, d) - want, _self_x(b, d) - want
    for _ in range(6):
        if abs(fb) < 0.02 or fa == fb:
            break
        a, b, fa = b, b - fb * (b - a) / (fb - fa), fb
        b = min(0.6, max(0.3, b))
        fb = _self_x(b, d) - want
    return b


# ---------------------------------------------------------------- wire antennas
def dipole(p, lam, f):
    r, k = p["d_mm"] / 2000, _cap(p)
    L = 0.475 * lam * k
    cut = L * p["vf"]
    D = Design(rotate=p["mount"] == "vertical")
    D.wires = [([[0, -L / 2, 0], [0, 0, 0], [0, L / 2, 0]], r)]
    D.dims = [("Total length", cut, "tip to tip, including the feed gap", None), ("Each arm", cut / 2, "cut two", None)]
    D.marks = [([0, -L / 2, 0], [0, L / 2, 0], f"{_mm(cut):.0f} mm"), ([0, 0, 0], [0, L / 2, 0], f"{_mm(cut / 2):.0f} mm")]
    D.notes = ["Feed it at the centre through a 1:1 current balun: a ferrite clamp or 5-6 turns of the coax next to the feed point.",
               "Keep the coax at right angles to the arms for at least a quarter wave.",
               "Cut a little long and trim both ends equally."]
    return D


def vdipole(p, lam, f):
    r, k, a = p["d_mm"] / 2000, _cap(p), math.radians(p["angle"]) / 2
    arm = 0.2375 * lam * k
    cut = arm * p["vf"]
    e1, e2 = [arm * math.cos(a), arm * math.sin(a), 0], [arm * math.cos(a), -arm * math.sin(a), 0]
    D = Design(view="xy", rotate=p["mount"] == "vertical")
    D.wires = [([e2, [0, 0, 0], e1], r)]
    D.dims = [("Each arm", cut, "cut two", None), ("Angle between the arms", None, "", f"{p['angle']:.0f}°"),
              ("Tip to tip", 2 * cut * math.sin(a), "", None)]
    D.marks = [([0, 0, 0], e1, f"{_mm(cut):.0f} mm"), (e2, e1, f"{_mm(2 * cut * math.sin(a)):.0f} mm")]
    D.texts = [([0, 0, 0], f"{p['angle']:.0f}°")]
    D.notes = ["For 137 MHz satellites lay it flat (arms horizontal), with the V pointing north or south and clear sky around it.",
               "Being linear it loses 3 dB on circularly polarised satellites, but it has no null overhead and is very easy to build.",
               "Two rods in a screw terminal block are enough; add a ferrite clamp on the coax."]
    return D


def _radials(n, length, droop, z=0.0):
    a = math.radians(droop)
    return [[[0, 0, z], [length * math.cos(a) * math.cos(t), length * math.cos(a) * math.sin(t), z - length * math.sin(a)]]
            for t in (2 * PI * np.arange(n) / n)]


def _vertical(p, lam, D, L, rad, r):
    """Vertical radiator over radials or a metal sheet; feed at its base."""
    D.view = "xz"
    if p["ground"] == "metal sheet":
        D.screen = True
        D.wires = [([[0, 0, 0], [0, 0, L]], r)]
        D.extra = [([[-0.3 * lam, 0, 0], [0.3 * lam, 0, 0]], "metal")]
    else:
        D.wires = [([[0, 0, 0], [0, 0, L]], r)] + [(w, r) for w in _radials(p["radials"], rad, p["droop"])]
    D.ports = [(0, 0)]


def ground_plane(p, lam, f):
    r, k = p["d_mm"] / 2000, _cap(p)
    L, R = 0.236 * lam * k, 0.245 * lam
    cut, rc = L * p["vf"], R * p["vf"]
    D = Design()
    _vertical(p, lam, D, L, R, r)
    D.dims = [("Radiator", cut, "to the centre pin of the connector", None)]
    D.marks = [([0, 0, 0], [0, 0, L], f"{_mm(cut):.0f} mm")]
    if not D.screen:
        D.dims += [("Radials", rc, f"cut {p['radials']}", None), ("Radial droop", None, "below the horizontal", f"{p['droop']:.0f}°")]
        D.marks += [(D.wires[1][0][0], D.wires[1][0][1], f"{_mm(rc):.0f} mm")]
    D.notes = ["Radials bent down about 45° bring the impedance near 50 ohm; flat ones give about 23 ohm.",
               "A panel connector (SO-239, N) is a handy base: radiator on the pin, radials on the four screws.",
               "Put a ferrite clamp or a few turns of coax right below the radials, or the outside of the coax radiates too."]
    return D


def five_eighth(p, lam, f):
    r = p["d_mm"] / 2000
    L, R = p["length_wl"] * lam, 0.25 * lam
    cut, rc = L * p["vf"], R * p["vf"]
    D = Design(span=(0.94, 1.06))
    _vertical(p, lam, D, L, R, r)
    D.dims = [("Radiator", cut, "above the coil", None)]
    D.marks = [([0, 0, 0], [0, 0, L], f"{_mm(cut):.0f} mm")]
    if not D.screen:
        D.dims.append(("Radials", rc, f"cut {p['radials']}", None))
        D.marks.append((D.wires[1][0][0], D.wires[1][0][1], f"{_mm(rc):.0f} mm"))
    D.coil = True
    D.notes = ["The radiator is longer than resonance: the series coil at the base cancels its capacitive reactance.",
               "The extra gain toward the horizon needs a large flat ground (car roof); on short radials the lobe rises.",
               "Fine-tune by stretching or squeezing the coil."]
    return D


def folded_dipole(p, lam, f):
    r, k = p["d_mm"] / 2000, _cap(p)
    L, s = 0.465 * lam * k, p["spacing_mm"] / 1000
    cut = L * p["vf"]
    D = Design(rotate=p["mount"] == "vertical")
    D.wires = [([[0, 0, 0], [0, L / 2, 0], [0, L / 2, s], [0, -L / 2, s], [0, -L / 2, 0], [0, 0, 0]], r)]
    D.ports = [(0, 0)]
    D.dims = [("Overall length", cut, "outside to outside", None), ("Spacing", s, "centre to centre of the two conductors", None),
              ("Conductor needed", 2 * cut + 2 * s, "one piece, with the gap in the middle", None)]
    D.marks = [([0, -L / 2, 0], [0, L / 2, 0], f"{_mm(cut):.0f} mm"), ([0, L / 2, 0], [0, L / 2, s], f"{_mm(s):.0f} mm")]
    D.notes = ["About 280-300 ohm: use a 4:1 balun (half-wave coax loop) for 75 ohm, which leaves a fair match on 50 ohm too.",
               "It has more bandwidth than a plain dipole; the middle of the unbroken side may be earthed to the mast.",
               "300 ohm ribbon also works, with the insulation factor of the ribbon (about 0.9)."]
    return D


NBS = {3: (0.2, 7.1, [0.482, 0.442]), 5: (0.2, 9.2, [0.482, 0.428, 0.424, 0.428]), 6: (0.25, 10.2, [0.482, 0.428, 0.420, 0.420, 0.428]),
       12: (0.2, 12.25, [0.482, 0.432, 0.415, 0.407, 0.398, 0.390, 0.390, 0.390, 0.390, 0.398, 0.407])}
WU_SPACING = [0.2, 0.075, 0.18, 0.215, 0.25, 0.28, 0.30, 0.315, 0.33, 0.345, 0.36, 0.375]


def boom_correction(boom, lam, mount):
    """Extra element length in metres for a metal boom of diameter ``boom`` (m)."""
    if mount == "insulated / plastic boom" or boom <= 0:
        return 0.0
    b = min(boom / lam, 0.055)
    c = 2 * (12.5975 - 114.5 * b) * b * b * lam
    return c if mount == "through metal boom, in contact" else c / 2


def yagi(p, lam, f):
    n, r, d = p["elements"], p["d_mm"] / 2000, p["d_mm"] / 1000 / lam
    rule = p["rule"]
    if rule == "auto":
        rule = "NBS" if n in NBS else "DL6WU"
    if rule == "NBS" and n not in NBS:
        raise ValueError("the NBS tables cover 3, 5, 6 and 12 elements: choose one of those or the DL6WU rule")
    if rule == "NBS":
        gap, quoted, parts = NBS[n]
        pos = [0.0, 0.2] + [0.2 + gap * (i + 1) for i in range(n - 2)]
        ref = 0.0085
    else:
        parts = [0.482] + [-3e-6 * j ** 3 + 2e-4 * j * j - 0.0049 * j + 0.4595 for j in range(1, n - 1)]
        pos, quoted, ref = [0.0], None, 0.002
        for s in WU_SPACING[:n - 1]:
            pos.append(pos[-1] + s)
    # reflector: slope of figure 9 of the NBS note (thick inductive elements have no equal-reactance length); directors: same reactance
    parts = [0.482 - 0.0093 * math.log10(d / 0.0085)] + [same_reactance(round(x, 5), ref, round(d, 5)) for x in parts[1:]]
    drv = same_reactance(0.458, 0.0085, round(d, 5)) * _cap(p)
    lens = [parts[0], drv] + parts[1:]
    corr = boom_correction(p["boom_mm"] / 1000, lam, p["boom"])
    names = ["Reflector", "Driven element"] + [f"Director {i}" for i in range(1, n - 1)]
    D = Design(view="xy", rotate=p["mount"] == "vertical", span=(0.92, 1.08), seg=1 / 26 if n < 8 else 1 / 19)
    D.auto_tune = True
    for i, (x, l, name) in enumerate(zip(pos, lens, names)):
        x, l = x * lam, l * lam
        cut = l * p["vf"] + (corr if i != 1 else 0)
        D.wires.append(([[x, -l / 2, 0], [x, 0, 0], [x, l / 2, 0]], r))
        D.dims.append((name, cut, f"{_mm(x):.0f} mm from the reflector" if i else "at 0 mm", None))
        D.texts.append(([x, l / 2, 0], f"{'RE'[i] if i < 2 else 'D%d' % (i - 1)} {_mm(cut):.0f}"))
        if i and n <= 8:
            D.marks.append(([pos[i - 1] * lam, -0.27 * lam, 0], [x, -0.27 * lam, 0], f"{_mm(x - pos[i - 1] * lam):.0f}"))
    D.ports = [(1, 1)]
    end = pos[-1] * lam
    D.extra = [([[0, 0, 0], [end, 0, 0]], "boom")]
    D.marks.append(([0, -0.33 * lam, 0], [end, -0.33 * lam, 0], f"{_mm(end):.0f} mm"))
    D.dims.append(("Boom", end, "between the outer elements; add a few cm at each end", None))
    if corr:
        D.dims.append(("Boom correction", corr, "already added to the reflector and the directors", None))
    D.dims.append(("Rule", None, "", rule + (f", published gain {quoted + 2.15:.2f} dBi" if quoted else "")))
    D.notes = ["The reflector goes at the back; the antenna receives best from the side of the directors.",
               "The driven element must be insulated from a metal boom and split at the centre (or use a folded dipole of about the same length).",
               f"Cutting tolerance: about ±{_mm(0.003 * lam):.1f} mm for the directors."]
    if rule == "DL6WU" and n < 10:
        D.notes.append("The DL6WU family is meant for 10 elements or more; shorter ones work, with a worse front-to-back ratio.")
    if d < 0.001:
        D.warnings.append("The elements are thinner than the published curves cover (0.001 wavelengths).")
    if p["boom"] != "insulated / plastic boom" and p["boom_mm"] / 1000 / lam > 0.055:
        D.warnings.append("The boom is too thick for the correction formula (more than 0.055 wavelengths): use insulated elements above the boom.")
    return D


def moxon(p, lam, f):
    r, k = p["d_mm"] / 2000, _cap(p)
    x = math.log10(p["d_mm"] / 1000 / lam)
    A = (-0.0008571428571 * x * x - 0.009571428571 * x + 0.3398571429) * lam * k
    B = (-0.002142857143 * x * x - 0.02035714286 * x + 0.008285714286) * lam * k
    C = (0.001809523381 * x * x + 0.01780952381 * x + 0.05164285714) * lam
    T = (0.001 * x + 0.07178571429) * lam * k
    E = B + C + T
    v = p["vf"]
    D = Design(view="xy", rotate=p["mount"] == "vertical")
    D.wires = [([[E - B, -A / 2, 0], [E, -A / 2, 0], [E, 0, 0], [E, A / 2, 0], [E - B, A / 2, 0]], r),
               ([[T, -A / 2, 0], [0, -A / 2, 0], [0, A / 2, 0], [T, A / 2, 0]], r)]
    D.ports = [(0, 2)]
    D.dims = [("A: width", A * v, "of both elements", None), ("B: driven element tails", B * v, "bent toward the reflector", None),
              ("C: gap between the tips", C, "critical: fix it with a plastic tube", None), ("D: reflector tails", T * v, "", None),
              ("E: depth", (B + T) * v + C, "", None), ("Driven element wire", (A + 2 * B) * v, "split at the centre", None),
              ("Reflector wire", (A + 2 * T) * v, "", None)]
    y = A / 2
    D.marks = [([E, -y, 0], [E, y, 0], f"A {_mm(A * v):.0f}"), ([E, y, 0], [E - B, y, 0], f"B {_mm(B * v):.0f}"),
               ([E - B, y, 0], [T, y, 0], f"C {_mm(C):.0f}"), ([T, y, 0], [0, y, 0], f"D {_mm(T * v):.0f}")]
    D.extra = [([[0, 0, 0], [E, 0, 0]], "boom")]
    D.notes = ["Direct 50 ohm feed at the centre of the driven element, with a 1:1 choke.",
               "Very good front-to-back ratio in a small size; no metal boom correction is needed on a plastic or wooden frame.",
               "Vertical mounting suits FM voice, AIS and TETRA; the pattern is then a wide cardioid in azimuth."]
    if not -6 <= x <= -2:
        D.warnings.append("The wire diameter is outside the range of the Moxon formulas (1e-6 to 1e-2 wavelengths).")
    return D


def _jpole(p, lam, slim):
    r, k, s = p["d_mm"] / 2000, _cap(p), p["spacing_mm"] / 1000
    stub, rad = 0.24 * lam, 0.514 * lam * k
    tap = p["tap_pct"] / 100 * stub
    v, H = p["vf"], stub + rad
    feed = [[0, 0, tap], [0, s / 2, tap], [0, s, tap]]
    if slim:
        g = max(0.012 * lam, 4 * r)
        w = [[[0, s, stub], [0, s, tap], [0, s, 0], [0, 0, 0], [0, 0, tap], [0, 0, H], [0, s, H], [0, s, stub + g]]]
    else:
        w = [[[0, s, stub], [0, s, tap], [0, s, 0], [0, 0, 0], [0, 0, tap], [0, 0, H]]]
    D = Design(span=(0.94, 1.06), seg=1 / 26)
    D.wires = [(w[0], r), (feed, r)]
    D.ports = [(1, 1)]
    D.dims = [("Total height", H * v, "", None), ("Stub", stub * v, "short side, from the bottom", None),
              ("Tap", tap * v, "feed point, from the bottom", None), ("Spacing", s, "centre to centre", None)]
    D.marks = [([0, 0, 0], [0, 0, H], f"{_mm(H * v):.0f} mm"), ([0, s, 0], [0, s, stub], f"{_mm(stub * v):.0f} mm"),
               ([0, s + 0.02 * lam, 0], [0, s + 0.02 * lam, tap], f"tap {_mm(tap * v):.0f} mm")]
    if slim:
        D.dims.insert(2, ("Gap above the stub", g, "", None))
    return D


def jpole(p, lam, f):
    D = _jpole(p, lam, False)
    D.notes = ["Coax centre to the long side, shield to the stub side, both at the tap height; the bottom may be earthed.",
               "“Tune” finds the length and the tap for 50 ohm. When building, slide the tap for the lowest SWR.",
               "Needs a choke below the feed point: without it the coax becomes part of the antenna."]
    return D


def slim_jim(p, lam, f):
    D = _jpole(p, lam, True)
    D.notes = ["A J-pole with a folded half-wave radiator; often made of 300 or 450 ohm ribbon (set the insulation factor to about 0.9).",
               "In free space the model gives practically the gain of a J-pole or a dipole, not the 6 dB sometimes claimed.",
               "“Tune” finds the length and the tap for 50 ohm. Add a choke below the feed point."]
    return D


def collinear(p, lam, f):
    n, cable = p["sections"], p["coax"]
    z0, vf, dia = COAX[cable][:3]
    r = dia / 2000
    sec, whip = vf * lam / 2, 0.2375 * lam
    z = [0.0, whip] + [whip + sec * (i + 1) for i in range(n)] + [2 * whip + sec * n]
    D = Design(view="xz", span=(0.95, 1.05), seg=1 / 22)
    D.wires = [([[0, 0, x] for x in z], r)]
    D.ports = [(0, i + 1) for i in range(n + 1)]
    beta0 = 2 * PI / (lam * vf)

    def excite(Y, fr):
        """Port voltages when every joint is linked to the next by one crossed section of coax."""
        g = coax_db(cable, 1, fr) / 8.686 + 1j * beta0 * fr / f
        y11, y12 = 1 / (z0 * np.tanh(g * sec)), 1 / (z0 * np.sinh(g * sec))          # +y12: -1/(z0 sinh), crossed
        N = np.zeros_like(Y)
        for i in range(n):
            N[i, i] += y11
            N[i + 1, i + 1] += y11
            N[i, i + 1] += y12
            N[i + 1, i] += y12
        e = np.zeros(n + 1, complex)
        e[0] = 1
        v = np.linalg.solve(Y + N, e)
        return v / v[0], 1 / v[0]
    D.excite = excite
    D.dims = [("Coax sections", sec, f"cut {n}, electrical half waves (shield to shield)", None),
              ("Top whip", whip, "quarter wave, on the centre of the last section", None),
              ("Bottom sleeve", whip, "quarter-wave tube over the feed coax, or a ferrite choke at this distance", None),
              ("Total height", z[-1], "", None), ("Cable", None, "", f"{cable}, {z0} ohm, velocity factor {vf}")]
    D.marks = [([0, 0, z[1]], [0, 0, z[2]], f"{_mm(sec):.0f} mm"), ([0, 0, z[-2]], [0, 0, z[-1]], f"{_mm(whip):.0f} mm"),
               ([0, 0, 0], [0, 0, z[1]], f"{_mm(whip):.0f} mm"), ([-0.35 * lam, 0, 0], [-0.35 * lam, 0, z[-1]], f"{_mm(z[-1]):.0f} mm")]
    D.texts = [([0, 0, x], "×") for x in z[1:-1]]
    D.notes = ["At each joint (×) the centre conductor of one section goes to the shield of the next and the other way round.",
               "Measure the velocity factor of your cable: 2 % of error in the sections spoils the pattern.",
               "Put it inside a PVC or fibreglass tube; the plastic lowers the frequency slightly.",
               "The model includes the outside of the shields, the sections as crossed lossy lines and an ideal choke below the sleeve."]
    return D


def turnstile(p, lam, f):
    r, k = p["d_mm"] / 2000, _cap(p)
    L, h, zc = 0.475 * lam * k, p["spacing_wl"] * lam, p["phasing_ohm"]
    off = max(5 * r, 0.004 * lam)
    D = Design(view="yz", pol=p["hand"])
    refl = p["reflector"]
    D.screen = refl == "metal screen"
    base = h if refl != "none" else 0
    D.wires = [([[0, -L / 2, base], [0, 0, base], [0, L / 2, base]], r), ([[-L / 2, 0, base + off], [0, 0, base + off], [L / 2, 0, base + off]], r)]
    D.ports = [(0, 1), (1, 1)]
    Lr = 0.5 * lam
    if refl == "crossed rods":
        D.wires += [([[0, -Lr / 2, 0], [0, Lr / 2, 0]], r), ([[-Lr / 2, 0, off], [Lr / 2, 0, off]], r)]
    if D.screen:
        D.extra = [([[0, -0.35 * lam, 0], [0, 0.35 * lam, 0]], "metal")]
    sign = -1 if p["hand"] == "RHCP" else 1

    def excite(Y, fr):
        """The second dipole hangs from the first through a quarter-wave line; its connection sense selects the hand."""
        t = PI / 2 * fr / f
        y11, y12 = -1j / (zc * math.tan(t)) if abs(math.tan(t)) < 1e6 else 0, sign * 1j / (zc * math.sin(t))
        v = np.linalg.solve(Y + np.array([[y11, y12], [y12, y11]]), np.array([1, 0], complex))
        return v / v[0], 1 / v[0]
    D.excite = excite
    v = p["vf"]
    D.dims = [("Dipoles", L * v, "cut two pairs of arms of half this", None)]
    if refl != "none":
        D.dims.append(("Height over the reflector", h, "", None))
    if refl == "crossed rods":
        D.dims.append(("Reflector rods", Lr * v, "cut two", None))
    if D.screen:
        D.dims.append(("Screen", 0.8 * lam, "minimum width", None))
    D.dims.append(("Phasing line", 0.25 * lam * 0.66, f"quarter wave of {zc:.0f} ohm coax with velocity factor 0.66 (0.82 for foam: {_mm(.205 * lam):.0f} mm)", None))
    D.marks = [([0, -L / 2, base], [0, L / 2, base], f"{_mm(L * v):.0f} mm")]
    if refl != "none":
        D.marks.append(([0, 0.26 * lam, 0], [0, 0.26 * lam, base], f"{_mm(h):.0f} mm"))
    D.notes = ["Two crossed dipoles, the second one fed 90° later through the phasing line: circular polarisation upward.",
               "Swapping the two wires of one dipole reverses the sense. Weather satellites are RHCP.",
               "3/8 of a wave over the reflector gives a wide lobe; 1/4 concentrates it overhead.",
               "Two dipoles in parallel give a low impedance; the model includes the phasing line without loss."]
    return D


QFH_TABLE = [1.045, 1.053, 1.060, 1.064, 1.068, 1.070, 1.070, 1.071, 1.071, 1.070, 1.070, 1.070, 1.070, 1.069, 1.069, 1.068, 1.067]


def qfh(p, lam, f):
    r, k, n, ratio = p["d_mm"] / 2000, _cap(p), p["turns"], p["ratio"]
    d137 = min(15.0, p["d_mm"] * 2.1803 / lam)
    lc = lam * float(np.interp(d137, range(17), QFH_TABLE)) * k
    hand = 1 if p["hand"] == "RHCP" else -1
    D = Design(view="yz", pol=p["hand"], seg=1 / 22, span=(0.94, 1.06))
    top = None
    sizes = []
    for i, (fac, rot) in enumerate(((1.026, 0.0), (0.975, PI / 2))):
        tot = lc * fac
        dia = tot / 2 / (1 + math.sqrt(1 / ratio ** 2 + (n * PI) ** 2))
        ht = dia / ratio
        sizes.append((dia, ht, tot))
        top = top or ht
        zt = top - i * max(5 * r, 0.003 * lam)
        zb = zt - ht
        t = np.linspace(0, 1, max(8, int(28 * n)) + 1)
        # Left-hand screw for RHCP; with the feed senses below the model puts the wanted lobe upward.
        ang = rot + hand * 2 * PI * n * t
        down = [[dia / 2 * math.cos(a), dia / 2 * math.sin(a), zt + (zb - zt) * x] for a, x in zip(ang, t)]
        up = [[-q[0], -q[1], q[2]] for q in down[::-1]]
        D.wires.append(([[0, 0, zt]] + down + up + [[0, 0, zt]], r))
        D.ports.append((i, 0))
    D.ports = [(0, 0), (1, 0)]
    sgn = -hand
    D.excite = lambda Y, fr: (np.array([1, sgn]), complex(np.array([1, sgn]) @ Y @ np.array([1, sgn])))
    v = p["vf"]
    (d1, h1, t1), (d2, h2, t2) = sizes
    side = [math.sqrt(h * h + (n * PI * d) ** 2) for d, h, _ in sizes]
    D.dims = [("Large loop: width", d1 * v, "horizontal tubes, centre to centre", None), ("Large loop: height", h1 * v, "", None),
              ("Large loop: conductor", t1 * v, f"total; each helical arm {_mm(side[0] * v):.0f} mm", None),
              ("Small loop: width", d2 * v, "", None), ("Small loop: height", h2 * v, "", None),
              ("Small loop: conductor", t2 * v, f"total; each helical arm {_mm(side[1] * v):.0f} mm", None),
              ("Twist", None, "from the top to the bottom", f"{360 * n:.0f}°")]
    D.marks = [([0, d1 / 2 + 0.04 * lam, 0], [0, d1 / 2 + 0.04 * lam, h1], f"{_mm(h1 * v):.0f} mm"),
               ([0, -d1 / 2, -0.03 * lam], [0, d1 / 2, -0.03 * lam], f"Ø {_mm(d1 * v):.0f} mm")]
    D.extra = [([[0, 0, 0], [0, 0, top]], "boom")]
    D.notes = ["Self-phasing: the large loop is inductive and the small one capacitive, which gives the 90° between them.",
               "Bring the coax up inside the mast and make the infinite balun: 4-5 turns of coax at the top or a ferrite.",
               "At the top the two halves of the feed each join one arm of the large loop and one of the small loop.",
               f"Seen from above, the arms turn {'counter-clockwise' if hand > 0 else 'clockwise'} going down. "
               "A reversed twist gives the opposite polarisation: check this before drilling."]
    return D


def helix(p, lam, f):
    r, n = p["d_mm"] / 2000, p["turns"]
    cl = p["circ_wl"] * lam
    R, pitch = cl / 2 / PI, cl * math.tan(math.radians(p["pitch"]))
    hand = 1 if p["hand"] == "RHCP" else -1
    z0 = max(0.02 * lam, 4 * r)
    t = np.linspace(0, n, 12 * n + 1)
    pts = [[R, 0, 0]] + [[R * math.cos(2 * PI * x), hand * R * math.sin(2 * PI * x), z0 + pitch * x] for x in t]
    D = Design(view="yz", pol=p["hand"], screen=True, span=(0.86, 1.16), seg=1 / 9)
    D.wires, D.ports = [(pts, r)], [(0, 0)]
    H, g = z0 + pitch * n, 0.4 * lam
    wire = n * math.hypot(cl, pitch)
    D.dims = [("Diameter", 2 * R, "centre to centre of the wire", None), ("Turn spacing", pitch, "", None),
              ("Length", H, f"{n} turns", None), ("Wire needed", wire * p["vf"], "", None),
              ("Reflector", 0.8 * lam, "minimum diameter of the plate or mesh", None)]
    D.extra = [([[0, -g, 0], [0, g, 0]], "metal"), ([[0, 0, 0], [0, 0, H]], "boom")]
    D.marks = [([0, -R, H + 0.05 * lam], [0, R, H + 0.05 * lam], f"Ø {_mm(2 * R):.0f} mm"),
               ([0, R + 0.1 * lam, 0], [0, R + 0.1 * lam, H], f"{_mm(H):.0f} mm")]
    D.notes = ["Points along its axis (up in the pattern); wind it like a normal right-hand screw for RHCP.",
               "Match it to 50 ohm with a quarter-wave section, or a flat strip on the first quarter turn close to the plate.",
               "The model uses an infinite reflector; with a real 0.8 wave plate there is some radiation backward."]
    if not 0.75 <= p["circ_wl"] <= 1.33 or not 11 <= p["pitch"] <= 15:
        D.warnings.append("Outside the axial-mode range of Kraus (circumference 0.75-1.33 wavelengths, pitch 11-15 degrees).")
    return D


def loop(p, lam, f):
    r, k = p["d_mm"] / 2000, _cap(p)
    P = 1.09 * lam * k
    D = Design(view="yz")
    sh = p["shape"]
    if sh == "square":
        s = P / 4
        pts = [[0, 0, 0], [0, s / 2, 0], [0, s / 2, s], [0, -s / 2, s], [0, -s / 2, 0], [0, 0, 0]]
        name, val = "Side", s
        D.marks = [(pts[1], pts[2], f"{_mm(s * p['vf']):.0f} mm")]
    elif sh == "diamond":
        s, q = P / 4, P / 4 / math.sqrt(2)
        pts = [[0, 0, 0], [0, q, q], [0, 0, 2 * q], [0, -q, q], [0, 0, 0]]
        name, val = "Side", s
        D.marks = [(pts[0], pts[1], f"{_mm(s * p['vf']):.0f} mm")]
    elif sh == "triangle":
        s = P / 3
        pts = [[0, 0, 0], [0, s / 2, 0], [0, 0, s * math.sqrt(3) / 2], [0, -s / 2, 0], [0, 0, 0]]
        name, val = "Side", s
        D.marks = [(pts[1], pts[2], f"{_mm(s * p['vf']):.0f} mm")]
    else:
        R = P / 2 / PI
        a = np.linspace(-PI / 2, 3 * PI / 2, 33)
        pts = [[0, R * math.cos(x), R + R * math.sin(x)] for x in a]
        name, val = "Diameter", 2 * R
        D.marks = [([0, -R, R], [0, R, R], f"Ø {_mm(2 * R * p['vf']):.0f} mm")]
    D.wires, D.ports, D.rotate = [(pts, r)], [(0, 0)], p["mount"] == "vertical"
    if D.rotate:                                                          # stand the feed on a side: rotate about the axis
        D.view = "yz"
    D.dims = [("Conductor length", P * p["vf"], "whole loop", None), (name, val * p["vf"], "", None)]
    D.notes = ["Receives best through the loop (front and back), about 1 dB more than a dipole.",
               "Fed at the bottom or the top it is horizontally polarised, at a side vertically.",
               "About 110-130 ohm: a quarter-wave section of 75 ohm coax takes it to 50 ohm."]
    return D


# ---------------------------------------------------------------- formulas only
def small_loop(p, lam, f):
    a, r, w = p["loop_mm"] / 2000, p["d_mm"] / 2000, 2 * PI * f
    if 2 * PI * a > 0.3 * lam:
        raise ValueError(f"the loop is not small at this frequency: its diameter must stay below {_mm(0.3 * lam / PI):.0f} mm")
    if r > a / 4:
        raise ValueError("the conductor is too thick for this loop")
    rs = math.sqrt(w * MU0 / 2 / MATERIALS[p["material"]])
    rr = 31171 * (PI * a * a / lam ** 2) ** 2
    rl = rs * a / r
    ind = MU0 * a * (math.log(8 * a / r) - 2)
    q, eff = w * ind / (rr + rl), rr / (rr + rl)
    cap = 1 / (w * w * ind)
    D = Design(view="yz", rotate=False)
    t = np.linspace(0, 2 * PI, 49)
    D.extra = [([[0, a * math.sin(x), a - a * math.cos(x)] for x in t[1:-1]], "wire"),
               ([[0, a / 5 * math.sin(x), 0.25 * a + a / 5 - a / 5 * math.cos(x)] for x in t], "feed")]
    D.dims = [("Loop diameter", 2 * a, "", None), ("Conductor length", 2 * PI * a, "", None),
              ("Coupling loop diameter", 2 * a / 5, "fed by the coax, opposite the capacitor", None),
              ("Tuning capacitor", None, "with low loss (air)", f"{cap * 1e12:.1f} pF"),
              ("Inductance", None, "", f"{ind * 1e9:.0f} nH"), ("Q", None, "copper loss only", f"{q:.0f}")]
    D.marks = [([0, -a, a], [0, a, a], f"Ø {_mm(2 * a):.0f} mm")]
    D.est = {"z": 50 + 0j, "q": q, "gain": 1.76 + 10 * math.log10(eff), "eff": eff,
             "pattern": lambda th, ph: 1.5 * eff * (1 - (np.sin(th) * np.cos(ph)) ** 2)}
    D.notes = ["Below about 30 MHz external noise dominates, so a low efficiency hardly matters for reception; the deep nulls help "
               "to reject a local noise source.",
               "It must be retuned with the capacitor for every frequency; the size of the coupling loop sets the match.",
               "Capacitor, solder joints and nearby objects lower the efficiency further."]
    return D


def discone(p, lam, f):
    # lowest frequency = the target
    slant = 0.25 * lam
    base = slant                                                        # 60 degree cone
    disc, top = 0.7 * base, max(p["d_mm"] / 1000 * 2, 0.02 * slant)
    gap = 0.3 * top
    h = slant * math.cos(PI / 6)
    D = Design(view="yz", band=(f, 8 * f))
    D.extra = [([[0, -base / 2, 0], [0, -top / 2, h], [0, top / 2, h], [0, base / 2, 0]], "wire"), ([[0, -disc / 2, h + gap], [0, disc / 2, h + gap]], "wire")]
    D.dims = [("Cone rods (slant)", slant, "8 or more, 60° cone", None), ("Cone base diameter", base, "", None),
              ("Disc diameter", disc, "8 or more radial rods, or sheet", None), ("Cone top diameter", top, "", None),
              ("Gap disc to cone", gap, "", None)]
    D.marks = [([0, base / 2, 0], [0, top / 2, h], f"{_mm(slant):.0f} mm"), ([0, -base / 2, 0], [0, base / 2, 0], f"Ø {_mm(base):.0f} mm"),
               ([0, -disc / 2, h + gap], [0, disc / 2, h + gap], f"Ø {_mm(disc):.0f} mm")]
    D.est = {"z": 50 + 0j, "q": None, "gain": 2.0, "eff": 1.0,
             "pattern": lambda th, ph: 10 ** 0.2 * np.maximum((np.cos(PI / 2 * np.cos(th)) / np.maximum(np.sin(th), 1e-6)) ** 2, 1e-4)}
    D.notes = ["The target frequency is the lowest one it covers; up to about 8 times that the SWR stays below 2-2.5.",
               "Coax centre to the disc, shield to the cone. No balun is needed.",
               "Wide band means no selectivity: strong FM broadcast signals reach the receiver at full strength, so consider a filter.",
               "Above about 3 times the lowest frequency the lobe tilts below or above the horizon."]
    return D


def patch(p, lam, f):
    er, h, tand = p["er"], p["h_mm"] / 1000, p["tan_d"]
    if h > 0.05 * lam:
        raise ValueError(f"substrate too thick for the patch formulas (limit {_mm(0.05 * lam):.1f} mm here)")
    circ = p["shape"] != "linear"
    k0 = 2 * PI / lam

    def length(W):
        ee = (er + 1) / 2 + (er - 1) / 2 / math.sqrt(1 + 12 * h / W)
        dl = 0.412 * h * (ee + 0.3) * (W / h + 0.264) / ((ee - 0.258) * (W / h + 0.8))
        return lam / 2 / math.sqrt(ee) - 2 * dl, ee
    W = lam / 2 * math.sqrt(2 / (er + 1))
    if circ:                                                          # square patch: W = L
        for _ in range(12):
            W = length(W)[0]
    L, ee = length(W)
    Le = lam / 2 / math.sqrt(ee)
    x = np.linspace(1e-6, PI - 1e-6, 721)
    s = (np.sin(k0 * W / 2 * np.cos(x)) / np.cos(x)) ** 2 * np.sin(x) ** 3
    dx = x[1] - x[0]
    g1 = s.sum() * dx / (120 * PI ** 2)
    a = k0 * L * np.sin(x)
    j0 = np.cos(a[:, None] * np.sin(np.linspace(0, PI, 60, endpoint=False) + PI / 120)).mean(1)
    g12 = (s * j0).sum() * dx / (120 * PI ** 2)
    rin = 1 / (2 * (g1 + g12))
    inset = L / PI * math.acos(math.sqrt(min(1, 50 / rin)))

    def raw(th, ph):
        """Two radiating slots over a ground plane; the resonant length lies along y."""
        ux, uy = np.sin(th) * np.cos(ph), np.sin(th) * np.sin(ph)
        u = np.sinc(W * ux / lam) ** 2 * np.cos(k0 * Le / 2 * uy) ** 2 * (1 - ux ** 2)
        return np.where(np.cos(th) > -1e-9, np.maximum(u, 1e-5), 1e-5)
    ct, w = np.polynomial.legendre.leggauss(40)
    ph = np.arange(72) * 2 * PI / 72
    direct = 4 * PI / float((w[:, None] / 2 * raw(np.arccos((ct + 1) / 2)[:, None], ph[None])).sum() * 2 * PI / 72)
    bw = 3.77 * (er - 1) / er ** 2 * W / L * h / lam if er > 1.05 else 1.4 * W / L * h / lam       # SWR 2, lossless
    qr, qd, qc = 1 / (math.sqrt(2) * max(bw, 1e-5)), 1 / max(tand, 1e-6), h * math.sqrt(PI * f * MU0 * 5.8e7)
    q = 1 / (1 / qr + 1 / qd + 1 / qc)
    eff = q / qr
    D = Design(view="xy", pol=p["shape"] if circ else "linear")
    gx, gy = max(1.6 * W, W + 6 * h), max(1.6 * L, L + 6 * h)
    box = lambda X, Y: [[-X / 2, -Y / 2, 0], [X / 2, -Y / 2, 0], [X / 2, Y / 2, 0], [-X / 2, Y / 2, 0], [-X / 2, -Y / 2, 0]]
    D.dims = [("Patch length", L, "resonant side", None), ("Patch width", W, "", None)]
    if circ:
        c = L / math.sqrt(2 * q)                                      # each corner: area S/(4Q)
        # fed on the bottom edge: the pair of cut corners selects the sense
        sx = 1 if p["shape"] == "RHCP" else -1
        pts = [[sx * (-W / 2 + c), -L / 2], [sx * W / 2, -L / 2], [sx * W / 2, L / 2 - c], [sx * (W / 2 - c), L / 2], [sx * -W / 2, L / 2],
               [sx * -W / 2, -L / 2 + c], [sx * (-W / 2 + c), -L / 2]]
        D.extra = [(box(gx, gy), "substrate"), ([[a, b, 0] for a, b in pts], "wire")]
        D.dims.append(("Truncated corners", c, "cut two opposite corners at 45°, this long on each side", None))
        D.pol = p["shape"]
    else:
        D.extra = [(box(gx, gy), "substrate"), (box(W, L), "wire")]
    D.extra.append(([[0, -gy / 2, 0], [0, -L / 2 + inset, 0]], "feed"))
    D.dims += [("Feed point from the edge", inset, "for 50 ohm, on the centre line", None), ("Ground plane", gx, f"minimum; by {_mm(gy):.1f} mm", None),
               ("Edge resistance", None, "", f"{rin:.0f} ohm")]
    D.marks = [([W / 2, -L / 2, 0], [W / 2, L / 2, 0], f"{_mm(L):.1f} mm"), ([-W / 2, L / 2, 0], [W / 2, L / 2, 0], f"{_mm(W):.1f} mm")]
    D.est = {"z": 50 + 0j, "q": q, "gain": 10 * math.log10(direct * eff), "eff": eff, "pattern": lambda th, ph: direct * eff * raw(th, ph)}
    D.notes = ["FR-4 is lossy and its permittivity varies by several per cent between batches: make a first one to measure and rescale.",
               "Low-loss laminate (Rogers, PTFE) or air spacing gives far more gain and bandwidth.",
               "Points up in the pattern. For GNSS a ready-made active ceramic patch is cheaper; this one is good for learning."]
    if q > 60:
        D.warnings.append("Very narrow: small errors of size or permittivity move it out of the band. Use a thicker substrate.")
    return D


TYPES = {
    "dipole": ("Half-wave dipole", dipole, {"mount": ORIENT, **WIRE}, "tune"),
    "vdipole": ("V-dipole", vdipole, {"angle": _n("Angle between arms", 120, 60, 180, "°", 5), "mount": ORIENT, **WIRE}, "tune"),
    "gp": ("Quarter-wave ground plane", ground_plane, {
        "ground": _c("Base", "radials", ["radials", "metal sheet"], "Metal sheet: a large plate or car roof"),
        "radials": _i("Radials", 4, 3, 8), "droop": _n("Radial droop", 45, 0, 70, "°", 5), **WIRE}, "tune"),
    "five8": ("5/8 wave vertical", five_eighth, {
        "ground": _c("Base", "metal sheet", ["radials", "metal sheet"], "Metal sheet: a large plate or car roof"),
        "length_wl": _n("Radiator", 0.625, 0.55, 0.65, "λ", 0.005), "radials": _i("Radials", 4, 3, 8), "droop": _n("Radial droop", 0, 0, 60, "°", 5),
        **NOTRIM}, None),
    "jpole": ("J-pole", jpole, {"tap_pct": _n("Tap height", 6.5, 2, 60, "% of stub", 0.5), "spacing_mm": _n("Spacing", None, 3, 200, "mm", 1), **WIRE}, "tap"),
    "slimjim": ("Slim jim", slim_jim, {"tap_pct": _n("Tap height", 10.5, 2, 60, "% of stub", 0.5), "spacing_mm": _n("Spacing", None, 3, 200, "mm", 1), **WIRE}, "tap"),
    "collinear": ("Coaxial collinear", collinear, {
        "sections": _i("Half-wave sections", 6, 1, 12), "coax": _c("Coax", "RG-58", list(COAX)), "material": MAT, "env": ENV, "height_m": HEIGHT}, None),
    "folded": ("Folded dipole", folded_dipole, {"spacing_mm": _n("Spacing", None, 3, 200, "mm", 1), "mount": ORIENT, **WIRE}, "tune"),
    "yagi": ("Yagi", yagi, {
        "elements": _i("Elements", 5, 3, 12), "rule": _c("Design rule", "auto", ["auto", "NBS", "DL6WU"], "NBS: 3, 5, 6 or 12 elements"),
        "boom": _c("Element mounting", "insulated / plastic boom", ["insulated / plastic boom", "through metal boom, insulated", "through metal boom, in contact"]),
        "boom_mm": _n("Boom diameter", 20, 2, 100, "mm", 1), "mount": ORIENT, **WIRE}, "tune"),
    "moxon": ("Moxon rectangle", moxon, {"mount": ORIENT, **WIRE}, "tune"),
    "qfh": ("QFH (quadrifilar helix)", qfh, {
        "ratio": _n("Width / height", 0.44, 0.25, 0.7, "", 0.01, "Lower values give better coverage near the horizon"), "turns": _n("Turns", 0.5, 0.25, 1, "", 0.25),
        "hand": _c("Polarisation", "RHCP", ["RHCP", "LHCP"]), **WIRE}, "tune"),
    "turnstile": ("Turnstile with reflector", turnstile, {
        "reflector": _c("Reflector", "crossed rods", ["crossed rods", "metal screen", "none"]), "spacing_wl": _n("Height over reflector", 0.375, 0.1, 0.6, "λ", 0.005),
        "phasing_ohm": _n("Phasing line", 75, 35, 100, "Ω", 1), "hand": _c("Polarisation", "RHCP", ["RHCP", "LHCP"]), **WIRE}, "tune"),
    "helix": ("Axial-mode helix", helix, {
        "turns": _i("Turns", 7, 3, 12), "circ_wl": _n("Circumference", 1.15, 0.7, 1.4, "λ", 0.01), "pitch": _n("Pitch angle", 13, 8, 18, "°", 0.5),
        "hand": _c("Polarisation", "RHCP", ["RHCP", "LHCP"]), "d_mm": D_MM, "vf": VF, "material": MAT}, None),
    "loop": ("Full-wave loop", loop, {"shape": _c("Shape", "square", ["square", "diamond", "triangle", "circle"]),
                                      "mount": _c("Polarisation", "horizontal", ["horizontal", "vertical"]), **WIRE}, "tune"),
    "discone": ("Discone", discone, {"d_mm": D_MM}, None),
    "patch": ("Patch", patch, {
        "shape": _c("Polarisation", "RHCP", ["linear", "RHCP", "LHCP"], "Circular: square patch with two truncated corners"),
        "er": _n("Relative permittivity", 4.4, 1, 12, "", 0.05, "FR-4 about 4.4, RO4350 3.66, PTFE 2.2, air 1"), "h_mm": _n("Substrate thickness", None, 0.2, 30, "mm", 0.1),
        "tan_d": _n("Loss tangent", 0.018, 0, 0.1, "", 0.001, "FR-4 about 0.018, RO4350 0.004")}, None),
    "smallloop": ("Small magnetic loop", small_loop, {"loop_mm": _n("Loop diameter", None, 20, 3000, "mm", 10), "d_mm": D_MM, "material": MAT}, None),
}
PRESETS = [                                                              # want: polarisation V / H / R / any, coverage horizon / sky / any
    ("fm", "FM broadcast", 98e6, 87.5e6, 108e6, "any", "horizon"), ("air", "Airband", 127e6, 118e6, 137e6, "V", "horizon"),
    ("meteor", "NOAA / Meteor satellites 137", 137.5e6, 137e6, 138e6, "R", "sky"), ("2m", "2 m amateur band", 145e6, 144e6, 146e6, "V", "horizon"),
    ("aprs", "APRS 144.8", 144.8e6, 144.75e6, 144.85e6, "V", "horizon"), ("iss", "ISS / amateur satellites 145.8", 145.8e6, 145.79e6, 146e6, "any", "sky"),
    ("ais", "AIS 162", 162e6, 161.95e6, 162.05e6, "V", "horizon"), ("tetra", "TETRA 380-400", 390e6, 380e6, 400e6, "V", "horizon"),
    ("sonde", "Radiosondes 403", 403e6, 400e6, 406e6, "V", "both"), ("ism433", "ISM 433", 433.92e6, 433.05e6, 434.79e6, "any", "horizon"),
    ("70cm", "70 cm amateur band", 435e6, 430e6, 440e6, "V", "horizon"), ("pmr", "PMR446", 446.1e6, 446e6, 446.2e6, "V", "horizon"),
    ("lora868", "LoRa / ISM 868", 868e6, 863e6, 870e6, "V", "horizon"), ("lora915", "LoRa / ISM 915", 915e6, 902e6, 928e6, "V", "horizon"),
    ("adsb", "ADS-B 1090", 1090e6, 1089e6, 1091e6, "V", "horizon"), ("gps", "GNSS L1", 1575.42e6, 1573e6, 1578e6, "R", "sky"),
]


def types_info() -> list[dict]:
    return [{"id": k, "title": t, "params": spec, "tune": tune is not None, "method": "estimate" if k in ("discone", "patch", "smallloop") else "simulated"}
            for k, (t, _, spec, tune) in TYPES.items()]


def presets_info() -> list[dict]:
    return [dict(zip(("id", "title", "freq_hz", "lo_hz", "hi_hz", "pol", "cover"), x)) for x in PRESETS]


def normalise(kind, freq_hz, params, fill=True) -> tuple[dict, list[str]]:
    """Checked parameters (blank ones resolved when ``fill``) and the names of those that were blank."""
    if not isinstance(kind, str) or kind not in TYPES:
        raise ValueError("unknown antenna type")
    if isinstance(freq_hz, bool) or not isinstance(freq_hz, (int, float)) or not math.isfinite(freq_hz) or not 1e6 <= freq_hz <= 6e9:
        raise ValueError("the frequency must be between 1 MHz and 6 GHz")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    spec, lam = TYPES[kind][2], C0 / freq_hz
    out, auto = {}, []
    for k, s in spec.items():
        v = params.get(k)
        if v is None or v == "":
            auto.append(k)
            v = s["default"]
            if v is None and k == "d_mm":
                v = _wire_d(lam)
            elif k == "spacing_mm":
                v = max(3.0, round(min(50.0, max(lam * 1000 * 0.012, 6 * out_d(params, lam))), 1))
            elif k == "h_mm":
                v = 1.6 if freq_hz > 1.2e9 else round(1.6 * 1.2e9 / freq_hz, 1)
                v = min(30.0, v)
            elif k == "loop_mm":
                v = min(3000.0, max(20.0, round(lam * 1000 * 0.05, -1)))
        elif s["kind"] == "choice":
            if v not in s["options"]:
                raise ValueError(f"{s['label']}: choose one of the options")
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(f"{s['label']} must be a number")
            if not s["min"] <= v <= s["max"]:
                raise ValueError(f"{s['label']} must be between {s['min']:g} and {s['max']:g} {s['unit']}".strip())
            if s["kind"] == "int":
                if v != int(v):
                    raise ValueError(f"{s['label']} must be a whole number")
                v = int(v)
        out[k] = v
    if "d_mm" in out and kind not in ("discone", "smallloop"):
        lim = 0.02 if kind == "yagi" else 0.012 if kind in ("jpole", "slimjim", "qfh", "helix", "folded", "turnstile") else 0.02
        if out["d_mm"] / 1000 > lim * lam:
            raise ValueError(f"conductor too thick for this antenna at this frequency (limit {lim * lam * 1000:.1f} mm)")
    if "spacing_mm" in out:
        s = out["spacing_mm"]
        if s < 3 * out["d_mm"]:
            raise ValueError("the spacing must be at least 3 conductor diameters")
        if s / 1000 > 0.06 * lam:
            raise ValueError(f"the spacing is too large for a transmission line (limit {60 * lam:.0f} mm)")
    if not fill:
        out = {k: v for k, v in out.items() if k not in auto}
    return out, auto


def out_d(params, lam):
    d = params.get("d_mm")
    return d if isinstance(d, (int, float)) and not isinstance(d, bool) else _wire_d(lam)


__all__ = ["COAX", "MomError", "TYPES", "Design", "normalise", "presets_info", "same_reactance", "types_info"]
