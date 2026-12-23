"""Guess what a detected signal is (from its frequency, occupied bandwidth and activity) and which WebSDR app can
open it.  Pure functions, no I/O.  The result is a ranked list, so the UI can show a single obvious action or, when
the evidence is ambiguous, several options.

Band plan used: Europe (ITU region 1), in particular Spain.  Rules are heuristics, not a decoder: e.g. a 25 kHz wide
carrier at 420 MHz is "probably TETRA" but could be an analogue PMR repeater, so both are offered."""
from __future__ import annotations

# app id -> (icon, name) for the labels the UI shows
APPS = {"fm": ("📻", "FM radio"), "tetra": ("📡", "TETRA"), "lora": ("〰️", "LoRa"), "adsb": ("✈️", "ADS-B"),
        "aprs": ("📍", "APRS"), "ism": ("🌡️", "433 sensors"), "sat": ("🛰️", "Satellites"),
        "ais": ("🚢", "AIS"), "dmr": ("📟", "DMR"), "sonde": ("🎈", "Radiosondes")}
MODE_NAMES = {"wfm": "WFM", "nfm": "NFM", "am": "AM"}


def _between(x: float, a: float, b: float) -> bool:
    return a <= x <= b


def suggest(freq_hz: float, bw_hz: float | None = None, duty: float | None = None, limit: int = 4) -> list[dict]:
    """Ranked suggestions ``[{app, mode, label, score, reason}]`` (``app`` is None for "recognised, but no app can open it").
    ``duty`` is the % of sweeps in which the signal was present (None = unknown)."""
    f = float(freq_hz) / 1e6
    bw = float(bw_hz) if bw_hz else 0.0
    bursty = duty is not None and duty < 25.0
    steady = duty is not None and duty >= 70.0
    out: dict[tuple, dict] = {}

    def add(app, mode, label, score, reason):
        score = max(0.0, min(1.0, score))
        key = (app, mode, label if app is None else None)
        if key not in out or out[key]["score"] < score:
            out[key] = {"app": app, "mode": mode, "label": label, "score": round(score, 2), "reason": reason}

    narrow = 0 < bw <= 16e3
    mid = 16e3 < bw <= 32e3
    wide = bw >= 100e3

    if _between(f, 87.5, 108.0):
        if wide or bw == 0:
            add("fm", "wfm", "FM broadcast", 0.95 if wide else 0.7, "FM broadcast band and FM-like bandwidth")
        else:
            add("fm", "nfm", "Narrow signal in FM band", 0.3, "too narrow for broadcast FM (spur?)")
    elif _between(f, 108.0, 118.0):
        add("fm", "am", "Aeronautical radionavigation (VOR/ILS)", 0.5, "air navigation aids band (AM)")
    elif _between(f, 118.0, 137.0):
        add("fm", "am", "Airband (AM voice)", 0.9, "aeronautical band, AM voice")
        add("fm", "nfm", "Narrow FM voice", 0.15, "unlikely in the airband")
    elif _between(f, 137.0, 138.0):
        add(None, None, "Weather satellite (APT/LRPT)", 0.7 if 20e3 <= bw <= 150e3 else 0.4, "weather satellite band")
        add("sat", None, "Satellite passes (Meteor LRPT / NOAA APT)", 0.6, "weather satellite band: pass prediction, Doppler tracking and decoding")
        add("fm", "wfm", "Listen as wide FM", 0.3, "no image decoder in WebSDR")
    elif _between(f, 144.0, 146.0):
        if abs(f - 144.800) <= 0.0125 or abs(f - 144.390) <= 0.0125:
            add("aprs", "nfm", "APRS", 0.9 if not steady else 0.7, "APRS frequency (144.800 EU / 144.390 NA)")
            add("fm", "nfm", "Narrow FM voice", 0.3, "could also be voice")
        elif _between(f, 145.8, 145.9):
            add("aprs", "nfm", "APRS / satellites (ISS)", 0.55, "amateur satellite sub-band")
            if abs(f - 145.800) <= 0.0125:
                add("sat", None, "ISS SSTV (special events)", 0.5, "145.800 MHz: ISS amateur SSTV, Doppler-tracked passes")
            add("fm", "nfm", "Narrow FM voice", 0.7, "amateur satellite sub-band")
        else:
            add("fm", "nfm", "2 m amateur (FM)", 0.85, "2 m band")
            add("aprs", "nfm", "APRS", 0.15, "only on 144.800 MHz")
    elif _between(f, 156.0, 162.1):
        if abs(f - 161.975) <= 0.0125 or abs(f - 162.025) <= 0.0125:
            add("ais", None, "AIS (ships)", 0.9, "AIS channels 161.975 / 162.025 MHz")
        add("fm", "nfm", "Marine VHF radio", 0.8, "marine VHF band")
    elif _between(f, 380.0, 400.0):
        add("tetra", None, "TETRA (emergency)", 0.85 if (mid or bw == 0) else 0.45,
            "TETRA emergency services band and ~25 kHz carrier")
        add("fm", "nfm", "Narrow FM voice", 0.25, "analogue alternative")
    elif _between(f, 400.0, 406.0):
        if bw < 40e3:
            add("sonde", None, "Radiosonde (weather balloon)", 0.8 if steady or duty is None else 0.6, "radiosonde band, narrow continuous carrier")
        add("fm", "nfm", "Narrow FM voice", 0.2, "unlikely in the radiosonde band")
    elif _between(f, 410.0, 430.0) or _between(f, 450.0, 470.0):
        if mid:
            add("tetra", None, "TETRA", 0.7 + (0.1 if steady else 0.0), "~25 kHz carrier in TETRA/PMR band")
            add("fm", "nfm", "Analogue PMR (FM)", 0.5, "could also be 25 kHz analogue voice")
        elif narrow:
            add("fm", "nfm", "Analogue PMR (FM)", 0.85, "narrow bandwidth: FM voice")
            add("dmr", None, "DMR", 0.5, "12.5 kHz channel: it may be digital")
            add("tetra", None, "TETRA", 0.1, "too narrow for TETRA")
        else:
            add("tetra", None, "TETRA", 0.45, "TETRA/PMR band")
            add("fm", "nfm", "Analogue PMR (FM)", 0.45, "TETRA/PMR band")
    elif _between(f, 430.0, 440.0) and not _between(f, 433.05, 434.79):
        add("fm", "nfm", "70 cm amateur", 0.75, "70 cm band")
        if narrow:
            add("dmr", None, "DMR", 0.4, "12.5 kHz channel: it may be a digital repeater")
        if mid:
            add("tetra", None, "TETRA", 0.3, "~25 kHz bandwidth")
    elif _between(f, 433.05, 434.79):
        if bw <= 40e3:
            add("ism", None, "433 MHz sensor / remote", 0.9 if bursty else 0.7, "433 MHz ISM band, narrow signal" + (" and bursty" if bursty else ""))
        if _between(bw, 8e3, 16e3) and steady:
            add("fm", "nfm", "LPD walkie-talkie (FM)", 0.6, "continuous voice-width carrier")
        if bw > 40e3:
            add("lora", None, "LoRa 433", 0.6, "LoRa-like bandwidth in the 433 MHz ISM band")
    elif _between(f, 446.0, 446.2):
        add("fm", "nfm", "PMR446 (FM)", 0.9, "PMR446 band")
        if f >= 446.1 and (narrow or bw == 0):
            add("dmr", None, "DMR (dPMR446 / DMR446)", 0.4, "digital half of the PMR446 band")
    elif _between(f, 470.0, 790.0) and bw >= 4e6:
        add(None, None, "Digital TV (DVB-T)", 0.8, "several MHz wide in the TV band")
    elif _between(f, 863.0, 870.0) or _between(f, 902.0, 928.0):
        if 100e3 <= bw <= 650e3:
            add("lora", None, "LoRa / LoRaWAN", 0.85 if bursty or duty is None else 0.6,
                "125–500 kHz wide in the sub-GHz ISM band" + (" and bursty signal" if bursty else ""))
        elif bw <= 100e3:
            add("ism", None, "Sensor / sub-GHz FSK", 0.65, "narrow signal in the SRD band")
            add("lora", None, "LoRa (narrow)", 0.35, "125 kHz LoRa poorly resolved by this sweep")
        else:
            add("lora", None, "LoRa / LoRaWAN", 0.5, "sub-GHz ISM band")
    elif _between(f, 925.0, 960.0) and bw >= 150e3:
        add(None, None, "GSM (cellular)", 0.8, "200 kHz carrier in the GSM band")
    elif _between(f, 1085.0, 1095.0):
        add("adsb", None, "ADS-B (aircraft)", 0.95, "1090 MHz, transponders")
    elif _between(f, 1029.0, 1031.0):
        add(None, None, "SSR/TCAS interrogations", 0.6, "1030 MHz")
    elif _between(f, 1574.0, 1577.0):
        add(None, None, "GPS L1", 0.7, "1575.42 MHz")

    # nothing specific matched: fall back on the bandwidth alone
    if not out:
        if wide:
            add("fm", "wfm", "Wideband (FM?)", 0.4, f"{bw / 1e3:.0f} kHz wide")
        elif narrow:
            add("fm", "nfm", "Narrow FM / AM voice", 0.5, f"{bw / 1e3:.1f} kHz wide")
            add("fm", "am", "AM voice", 0.25, "could also be AM")
        elif mid:
            add("fm", "nfm", "FM voice (25 kHz)", 0.4, "~25 kHz bandwidth")
            add("tetra", None, "TETRA", 0.2, "~25 kHz bandwidth")
        else:
            add("fm", "nfm", "Listen in NFM", 0.3, "unidentified")
    ranked = sorted(out.values(), key=lambda s: -s["score"])
    return ranked[:limit]


def is_ambiguous(sugs: list[dict]) -> bool:
    """True when the UI should offer several options rather than one obvious action."""
    openable = [s for s in sugs if s["app"]]
    if len(openable) < 2:
        return False
    return openable[0]["score"] < 0.7 or openable[0]["score"] - openable[1]["score"] < 0.25
