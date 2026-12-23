"""Ready-made channel plans for the scanner.  Every preset is an explicit table of ``(freq_hz, label)`` generated from the
band plan, so odd layouts (CB channel numbering, marine duplex pairs) are exact.  Presets can be toggled individually and
combined; custom ranges / single channels are added on top (see `channels.expand`).

Not included on purpose: 868 MHz (data / LoRa, not voice), AIS 161.975 / 162.025 MHz (digital) and the 6.25 kHz digital
PMR446 channels (dPMR / DMR need a digital decoder).  Tower / ATIS frequencies are airport specific: add yours as single
channels."""
from __future__ import annotations

from functools import lru_cache

# ------------------------------------------------------------------------------------------------- tables


def _pmr446():
    return [(446_006_250 + 12_500 * i, f"PMR {i + 1}") for i in range(16)]


def _lpd433():
    return [(433_075_000 + 25_000 * i, f"LPD {i + 1}") for i in range(69)]


CB_EU_KHZ = [26965, 26975, 26985, 27005, 27015, 27025, 27035, 27055, 27065, 27075, 27085, 27105, 27115, 27125, 27135, 27155,
             27165, 27175, 27185, 27205, 27215, 27225, 27255, 27235, 27245] + [27265 + 10 * i for i in range(15)]


def _cb():
    return [(k * 1000, f"CB {i + 1}" + (" (calling)" if i + 1 == 9 else "") + (" (emergency)" if i + 1 == 19 else ""))
            for i, k in enumerate(CB_EU_KHZ)]


MARINE_DUPLEX = set(range(1, 6)) | {7} | set(range(18, 29)) | set(range(60, 67)) | set(range(78, 87))
MARINE_NOTES = {16: "distress, safety, calling", 70: "DSC (digital selective calling, data)", 6: "intership safety", 13: "bridge to bridge",
                9: "calling (leisure)", 72: "intership", 77: "intership"}


def marine_ship_hz(n: int) -> int:
    """Ship-transmit frequency of marine VHF channel ``n`` (ITU Appendix 18, 1-28 and 60-88)."""
    return 156_000_000 + 50_000 * n if n <= 28 else 156_025_000 + 50_000 * (n - 60)


def _marine():
    out = []
    for n in list(range(1, 29)) + list(range(60, 89)):
        f = marine_ship_hz(n)
        note = f" ({MARINE_NOTES[n]})" if n in MARINE_NOTES else ""
        if n in MARINE_DUPLEX:                              # listen on both: ship-transmit and coast-transmit (+4.6 MHz)
            out.append((f, f"Marine {n} ship Tx{note}"))
            out.append((f + 4_600_000, f"Marine {n} coast Tx{note}"))
        else:
            out.append((f, f"Marine {n}{note}"))
    return out


def _air25():
    return [(118_000_000 + 25_000 * i, "") for i in range(760)]                 # 118.000 .. 136.975


def _air833():
    return [(round(118_000_000 + i * 25_000 / 3), "") for i in range(2280)]     # 8.33 kHz channel centres up to 136.9917


def _air_quick():
    return [(121_500_000, "121.500 international emergency"), (123_100_000, "123.100 SAR on scene"),
            (122_750_000, "122.750 air-to-air"), (123_450_000, "123.450 air-to-air (unofficial)"),
            (122_800_000, "122.800 unicom"), (121_600_000, "121.600 ground (typical)")]


def _grid(a, b, step):
    return [(f, "") for f in range(a, b + 1, step)]


def _frs():
    return ([(462_562_500 + 25_000 * i, f"FRS/GMRS {i + 1}") for i in range(7)] +
            [(467_562_500 + 25_000 * i, f"FRS {8 + i}") for i in range(7)] +
            [(462_550_000 + 25_000 * i, f"GMRS {15 + i}") for i in range(8)])


def _noaa():
    return [(162_400_000 + 25_000 * i, f"NOAA WX {i + 1}") for i in range(7)]


# id, label, group, mode, bw_hz, builder, default, note
_DEFS = [
    ("pmr446", "PMR446 (16 analogue channels)", "Licence-free", "nfm", 12500, _pmr446, True, "446.00625-446.19375 MHz, 12.5 kHz"),
    ("lpd433", "LPD433 (EU, 69 channels)", "Licence-free", "nfm", 25000, _lpd433, False, "433.075-434.775 MHz, 25 kHz"),
    ("cb_am", "CB 27 MHz (EU, 40 ch, AM)", "Licence-free", "am", 8000, _cb, False, "26.965-27.405 MHz, AM; ch 9 calling, ch 19 road"),
    ("cb_fm", "CB 27 MHz (EU, 40 ch, FM)", "Licence-free", "nfm", 10000, _cb, False, "same channels in FM; enable one of AM / FM"),
    ("frs", "FRS / GMRS (US, 22 channels)", "Licence-free", "nfm", 12500, _frs, False, "462 / 467 MHz, as used in the US"),
    ("marine", "Marine VHF (channels 1-88)", "Maritime", "nfm", 25000, _marine, False,
     "ITU plan; duplex channels are scanned on ship-Tx and coast-Tx; ch 16 = 156.800, ch 70 = DSC data 156.525"),
    ("noaa_wx", "NOAA weather radio (US)", "Maritime", "nfm", 25000, _noaa, False, "162.400-162.550 MHz"),
    ("air_quick", "Airband quick list", "Aviation", "am", 10000, _air_quick, False,
     "emergency 121.5 and common air-to-air; add your airport's tower / ATIS as single channels"),
    ("airband25", "Airband 118-137 MHz (25 kHz)", "Aviation", "am", 10000, _air25, False, "760 channels"),
    ("airband833", "Airband 118-137 MHz (8.33 kHz)", "Aviation", "am", 7000, _air833, False, "2280 channels: slow cycle"),
    ("amateur2m", "2 m amateur 144-146 MHz", "Amateur", "nfm", 12500, lambda: _grid(144_000_000, 146_000_000, 12_500), False, "12.5 kHz steps"),
    ("amateur70", "70 cm amateur 430-440 MHz", "Amateur", "nfm", 12500, lambda: _grid(430_000_000, 440_000_000, 12_500), False,
     "801 channels: slow cycle"),
    ("business_vhf", "Business radio VHF 150-174 MHz", "Professional", "nfm", 12500,
     lambda: _grid(150_000_000, 174_000_000, 12_500), False, "plain range, 12.5 kHz; allocations vary by country (includes marine)"),
    ("business_uhf", "Business radio UHF 450-470 MHz", "Professional", "nfm", 12500,
     lambda: _grid(450_000_000, 470_000_000, 12_500), False, "plain range, 12.5 kHz; allocations vary by country"),
]

SHORT = {"pmr446": "PMR446", "lpd433": "LPD433", "cb_am": "CB (AM)", "cb_fm": "CB (FM)", "frs": "FRS/GMRS", "marine": "Marine VHF",
         "noaa_wx": "NOAA WX", "air_quick": "Air emergency", "airband25": "Airband AM", "airband833": "Airband 8.33",
         "amateur2m": "2 m ham", "amateur70": "70 cm ham", "business_vhf": "Business VHF", "business_uhf": "Business UHF"}
PRESET_IDS = [d[0] for d in _DEFS]
DEFAULT_PRESETS = {d[0]: True for d in _DEFS if d[6]}


@lru_cache(maxsize=None)
def preset_table(pid: str) -> tuple:
    """``((freq_hz, label), ...)`` of a preset."""
    for d in _DEFS:
        if d[0] == pid:
            return tuple(d[5]())
    raise KeyError(pid)


def preset_meta(pid: str) -> dict:
    for d in _DEFS:
        if d[0] == pid:
            return {"id": d[0], "short": SHORT.get(d[0], d[0]), "label": d[1], "group": d[2], "mode": d[3], "bw_hz": d[4], "default": d[6], "note": d[7]}
    raise KeyError(pid)


def presets_info() -> list[dict]:
    """Metadata for the UI."""
    out = []
    for pid in PRESET_IDS:
        t = preset_table(pid)
        out.append({**preset_meta(pid), "count": len(t), "start_hz": min(f for f, _ in t), "stop_hz": max(f for f, _ in t)})
    return out


def preset_channels(pid: str):
    """`Channel` objects of a preset."""
    from .channels import Channel
    m = preset_meta(pid)
    return [Channel(int(f), m["mode"], float(m["bw_hz"]), lab, False, pid) for f, lab in preset_table(pid)]
