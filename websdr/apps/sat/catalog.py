"""Satellites the app knows about (status verified 2026-12; see docs/satellites.md).  Everything here can be overridden
in the UI: frequency, decoder, enabled/disabled."""
from __future__ import annotations

# group: CelesTrak GROUP used for the combined request (None = CATNR request)
SATELLITES = [
    {"catnr": 57166, "name": "METEOR-M2 3", "label": "Meteor-M2-3", "freq_hz": 137.9e6, "freqs_hz": [137.1e6, 137.9e6],
     "decoder": "lrpt", "bw_hz": 150000.0, "status": "active", "group": "weather", "enabled": True,
     "note": "LRPT (QPSK, 72 ksym/s). Transmits on 137.1 or 137.9 MHz and has been moved between them: check and override."},
    {"catnr": 59051, "name": "METEOR-M2 4", "label": "Meteor-M2-4", "freq_hz": 137.1e6, "freqs_hz": [137.1e6, 137.9e6],
     "decoder": "lrpt", "bw_hz": 150000.0, "status": "active", "group": "weather", "enabled": True,
     "note": "LRPT (QPSK, 72 ksym/s). Transmits on 137.1 or 137.9 MHz and has been moved between them: check and override."},
    {"catnr": 25544, "name": "ISS (ZARYA)", "label": "ISS", "freq_hz": 145.8e6, "freqs_hz": [145.8e6],
     "decoder": "sstv", "bw_hz": 16000.0, "status": "events", "group": "stations", "enabled": True,
     "note": "Amateur SSTV (usually PD120 or PD180) on 145.800 MHz NFM, only during special ARISS events. Silent otherwise."},
    {"catnr": 33591, "name": "NOAA 19", "label": "NOAA-19", "freq_hz": 137.1e6, "freqs_hz": [137.1e6],
     "decoder": "apt", "bw_hz": 40000.0, "status": "decommissioned", "group": "weather", "enabled": False,
     "note": "Decommissioned in 2025; its APT signal may still be radiated as data of opportunity but is unreliable and unconfirmed. May be silent."},
    {"catnr": 28654, "name": "NOAA 18", "label": "NOAA-18", "freq_hz": 137.9125e6, "freqs_hz": [137.9125e6],
     "decoder": "apt", "bw_hz": 40000.0, "status": "decommissioned", "group": "weather", "enabled": False,
     "note": "Decommissioned in 2025; APT may be silent or intermittent."},
    {"catnr": 25338, "name": "NOAA 15", "label": "NOAA-15", "freq_hz": 137.62e6, "freqs_hz": [137.62e6],
     "decoder": "apt", "bw_hz": 40000.0, "status": "decommissioned", "group": "weather", "enabled": False,
     "note": "Decommissioned in 2025; APT may be silent or intermittent."},
]
BY_CATNR = {s["catnr"]: s for s in SATELLITES}
STATUS_TEXT = {"active": "active", "events": "SSTV only during special events",
               "decommissioned": "decommissioned (2025), may be silent"}


def antenna_note(freq_hz: float, max_el: float) -> str:
    """Short antenna / expectation hint for a pass."""
    if freq_hz < 140e6:                                       # 137 MHz weather band, right-hand circular polarisation
        if max_el >= 60:
            return "High pass: a V-dipole has a weak spot overhead; a QFH or turnstile keeps full signal. Best image quality."
        if max_el >= 35:
            return "Good pass: V-dipole (120 deg, horizontal, spread N-S) or QFH should give a clean image."
        if max_el >= 20:
            return "Medium-low pass: clear horizon needed; image will be noisy at the edges."
        return "Low pass: only with a clear horizon and a QFH/preamp; expect a short, noisy image."
    if max_el >= 50:
        return "High pass: a vertical whip or J-pole is enough; Doppler is fastest at closest approach."
    if max_el >= 20:
        return "Medium pass: vertical or quarter-wave antenna with a clear view; Doppler tracking matters."
    return "Low pass: weak and short; a directional 2 m Yagi helps."
