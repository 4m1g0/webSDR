"""Receiving station arithmetic: cable and connector loss, noise figure of the chain (Friis) and path loss.

Sources.  LMR cables: the k1*sqrt(f) + k2*f formulas of the Times Microwave data sheets (nominal, 25 C).  Aircell 7, Ecoflex 10 / 15,
Aircom Plus, H-155: 144 / 432 / 1296 MHz values of the table by SV1BSX (qsl.net/sv1bsx/coaxial_data.htm).  RG-58, RG-213, LDF4-50 and
RG-174, RG-6, RG-11: chart by W4RP (w4rp.com/ref/coax.html).  RG-316: Belden 83284 data sheet (100 / 400 / 1000 MHz).  Table values are
fitted with the same two-term law (skin effect + dielectric).  Real cables of the same RG number differ by 10-20 %.
Connectors: usual rule-of-thumb losses, not data-sheet values.  External noise: man-made median and galactic noise of Recommendation
ITU-R P.372 (valid to about 250 MHz, extrapolated above).
"""
from __future__ import annotations

import math

import numpy as np

T0 = 290.0
C0 = 299792458.0
FT100 = 100 / 30.48                       # dB per 100 ft -> dB per 100 m


def _fit(points, scale=1.0):
    """Least squares (relative error) of k1*sqrt(f) + k2*f, both >= 0, to [(MHz, dB)]."""
    f, y = np.array(points, float).T
    y = y * scale
    A = np.stack([np.sqrt(f), f], -1) / y[:, None]
    k = np.linalg.lstsq(A, np.ones(len(f)), rcond=None)[0]
    if k.min() < 0:
        i = int(np.argmax(k))
        k = np.zeros(2)
        k[i] = (A[:, i]).sum() / (A[:, i] ** 2).sum()
    return float(k[0]), float(k[1])


def _lmr(k1, k2):
    return k1 * FT100, k2 * FT100


# name -> (impedance, velocity factor, outer diameter of the braid in mm (approx.), (k1, k2) for dB/100 m with f in MHz, source)
COAX = {
    "RG-174": (50, 0.66, 1.9, _fit([(100, 8.9), (400, 17.3), (900, 27.9)], FT100), "W4RP chart"),
    "RG-316": (50, 0.695, 2.0, _fit([(100, 8.3), (400, 17.5), (1000, 29.0)], FT100), "Belden 83284"),
    "RG-58": (50, 0.66, 3.5, _fit([(150, 6.2), (450, 10.6), (900, 16.5)], FT100), "W4RP chart"),
    "RG-213": (50, 0.66, 8.1, _fit([(150, 2.8), (450, 5.2), (900, 8.0)], FT100), "W4RP chart"),
    "RG-6 (75 ohm)": (75, 0.82, 5.0, _fit([(100, 2.0), (400, 4.3), (900, 6.0)], FT100), "W4RP chart"),
    "RG-11 (75 ohm)": (75, 0.82, 8.0, _fit([(100, 1.6), (400, 3.5), (900, 5.4)], FT100), "W4RP chart"),
    "LMR-100A": (50, 0.66, 2.1, _lmr(0.709140, 0.001740), "Times Microwave"),
    "LMR-195": (50, 0.80, 3.5, _lmr(0.356860, 0.000470), "Times Microwave"),
    "LMR-200": (50, 0.83, 3.7, _lmr(0.320900, 0.000330), "Times Microwave"),
    "LMR-240": (50, 0.84, 4.5, _lmr(0.242080, 0.000330), "Times Microwave"),
    "LMR-400": (50, 0.85, 8.1, _lmr(0.122290, 0.000260), "Times Microwave"),
    "LMR-600": (50, 0.87, 12.4, _lmr(0.075550, 0.000260), "Times Microwave"),
    "H-155": (50, 0.79, 4.4, _fit([(144, 11.2), (432, 19.8), (1296, 34.9)]), "SV1BSX table"),
    "Aircell 7": (50, 0.83, 5.7, _fit([(144, 7.9), (432, 14.1), (1296, 26.1)]), "SV1BSX table"),
    "Ecoflex 10": (50, 0.86, 8.0, _fit([(144, 4.8), (432, 8.9), (1296, 16.5)]), "SV1BSX table"),
    "Ecoflex 15": (50, 0.86, 12.0, _fit([(144, 3.4), (432, 6.1), (1296, 11.4)]), "SV1BSX table"),
    "Aircom Plus": (50, 0.85, 8.2, _fit([(144, 4.5), (432, 8.2), (1296, 14.5)]), "SV1BSX table"),
    "LDF4-50 (1/2 in)": (50, 0.88, 14.0, _fit([(150, 0.85), (450, 1.5), (915, 2.2)], FT100), "W4RP chart"),
}
# loss in dB at 1 GHz, scaled with sqrt(f); rule of thumb for clean, well-fitted connectors
CONNECTORS = {"none": 0.0, "N": 0.05, "SMA": 0.05, "BNC": 0.1, "TNC": 0.08, "F": 0.15, "MCX": 0.1, "PL-259 / SO-239": 0.3}
NOISE_ENV = {"city": (76.8, 27.7), "residential": (72.5, 27.7), "rural": (67.2, 27.7), "quiet rural": (53.6, 28.6)}


def coax_db(name: str, length_m: float, f_hz: float) -> float:
    """Matched-line loss in dB."""
    k1, k2 = COAX[name][3]
    mhz = f_hz / 1e6
    return (k1 * math.sqrt(mhz) + k2 * mhz) * length_m / 100


def connector_db(name: str, count: int, f_hz: float) -> float:
    return CONNECTORS[name] * math.sqrt(f_hz / 1e9) * count


def cascade(stages) -> tuple[float, float]:
    """Friis: [(gain_db, nf_db)] from the antenna on -> (total gain dB, noise figure dB)."""
    g, f = 1.0, 1.0
    for gain, nf in stages:
        f += (10 ** (nf / 10) - 1) / g
        g *= 10 ** (gain / 10)
    return 10 * math.log10(g), 10 * math.log10(f)


def antenna_temp(env: str, f_hz: float) -> float:
    """External noise seen by the antenna in kelvin: man-made + galactic (ITU-R P.372) + about 100 K of ground and sky."""
    c, d = NOISE_ENV[env]
    lf = math.log10(f_hz / 1e6)
    return T0 * (10 ** ((c - d * lf) / 10) + 10 ** ((52 - 23 * lf) / 10)) + 100.0


def fspl_db(d_m: float, f_hz: float) -> float:
    return 20 * math.log10(4 * math.pi * d_m * f_hz / C0)


def horizon_km(h1: float, h2: float) -> float:
    """Radio horizon with 4/3 earth radius."""
    return 4.12 * (math.sqrt(max(h1, 0)) + math.sqrt(max(h2, 0)))


def two_ray_db(d_m: float, h1: float, h2: float, f_hz: float) -> tuple[float, float]:
    """(loss dB, breakpoint m) of the smooth-ground two-ray model: free space to the breakpoint, 40 log d beyond it."""
    bp = 4 * math.pi * h1 * h2 * f_hz / C0
    if d_m <= bp or min(h1, h2) <= 0:
        return fspl_db(d_m, f_hz), bp
    return 40 * math.log10(d_m) - 20 * math.log10(h1 * h2), bp


def _num(r: dict, key: str, default, lo: float, hi: float) -> float:
    v = r.get(key, default)
    if v is None or v == "":
        v = default
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f"{key} must be a number")
    if not lo <= v <= hi:
        raise ValueError(f"{key} must be between {lo:g} and {hi:g}")
    return float(v)


def _choice(r: dict, key: str, default, options):
    v = r.get(key, default)
    if not isinstance(v, str) or v not in options:
        raise ValueError(f"unknown {key}")
    return v


def station(r: dict) -> dict:
    """Everything the station calculator shows for one request (see docs/antennas.md)."""
    f = _num(r, "freq_hz", 144e6, 1e6, 6e9)
    cable = _choice(r, "coax", "RG-58", COAX)
    length = _num(r, "length_m", 10, 0, 500)
    conn = _choice(r, "connector", "SMA", CONNECTORS)
    n = int(_num(r, "connectors", 2, 0, 20))
    lna_g, lna_nf = _num(r, "lna_gain_db", 20, 0, 60), _num(r, "lna_nf_db", 1, 0, 20)
    rx_nf = _num(r, "rx_nf_db", 6, 0, 40)
    pre = _num(r, "pre_loss_db", 0, 0, 30)                                # filter, jumper: before the amplifier at the mast
    ant_g = _num(r, "antenna_gain_dbi", 2.15, -40, 40)
    bw = _num(r, "bandwidth_hz", 12500, 1, 2e7)
    env = _choice(r, "noise", "residential", NOISE_ENV)
    d, h1, h2 = _num(r, "distance_km", 20, 0.001, 4e5), _num(r, "height_m", 10, 0, 1e4), _num(r, "remote_height_m", 2, 0, 4e7)
    tx_w = _num(r, "remote_w", 1, 0, 1e6)
    snr = _num(r, "snr_db", 10, -30, 60)
    c_loss, k_loss = coax_db(cable, length, f), connector_db(conn, n, f)
    line = (-(c_loss + k_loss), c_loss + k_loss)
    rx = (0.0, rx_nf)
    ta = antenna_temp(env, f)
    chains = {"no amplifier": [(-pre, pre), line, rx], "amplifier at the antenna": [(-pre, pre), (lna_g, lna_nf), line, rx],
              "amplifier at the receiver": [(-pre, pre), line, (lna_g, lna_nf), rx]}
    out = []
    for name, st in chains.items():
        g, nf = cascade(st)
        t_sys = ta + T0 * (10 ** (nf / 10) - 1)
        out.append({"name": name, "gain_db": g, "nf_db": nf, "t_sys_k": t_sys,
                    "floor_dbm": 10 * math.log10(1.380649e-23 * t_sys * bw * 1000),
                    "loss_vs_ideal_db": 10 * math.log10(t_sys / ta)})
    best = min(o["t_sys_k"] for o in out)
    gain = 10 * math.log10(out[0]["t_sys_k"] / best)
    if gain < 1:
        advice = f"An amplifier would improve the signal-to-noise ratio by only {gain:.1f} dB: external noise already dominates here."
    else:
        mast = 10 * math.log10(out[2]["t_sys_k"] / out[1]["t_sys_k"])
        advice = f"An amplifier improves the signal-to-noise ratio by up to {gain:.1f} dB"
        advice += f"; at the antenna it is {mast:.1f} dB better than at the receiver." if mast >= 0.3 \
            else "; here it makes little difference where it goes."
    if lna_g + 0 > 25 + c_loss + k_loss:
        advice += " This much gain overloads most SDR receivers near strong transmitters: put a band filter before it."
    loss = fspl_db(d * 1000, f)
    tr, bp = two_ray_db(d * 1000, h1, h2, f)
    hor = horizon_km(h1, h2)
    space = h2 > 5e4                                                      # a satellite: the horizon formula and two-ray do not apply
    link = {"fspl_db": loss, "horizon_km": None if space else hor, "beyond_horizon": not space and d > hor,
            "two_ray_db": None if space else tr, "breakpoint_km": None if space else bp / 1000}
    if tx_w > 0:
        used = max(loss, tr) if not space else loss
        prx = 10 * math.log10(tx_w * 1000) - used + ant_g
        link["received_dbm"] = prx                                        # at the antenna terminals, remote antenna 0 dBi
        for o in out:
            o["snr_db"] = prx - o["floor_dbm"]
            o["margin_db"] = o["snr_db"] - snr
    freqs = [50e6, 144e6, 433e6, 868e6, 1090e6, 1575.42e6]
    return {"freq_hz": f, "coax": cable, "length_m": length, "coax_db": c_loss, "connectors_db": k_loss, "line_db": c_loss + k_loss,
            "delivered_pct": 100 * 10 ** (-(c_loss + k_loss) / 10), "chains": out, "advice": advice, "t_ant_k": ta,
            "noise_extrapolated": f > 250e6, "link": link,
            "table": {"freqs": freqs, "rows": [{"name": k, "z": v[0], "vf": v[1], "source": v[4], "here_db": coax_db(k, length, f),
                                                "db_100m": [coax_db(k, 100, x) for x in freqs]} for k, v in COAX.items()]}}
