"""APRS encoders (AX.25 / APRS 1.0.1 information fields) and the demo traffic generator.

``AprsDemo.render(center_hz, fs, idx)`` is a pure function of the sample index: a 60 s loop of APRS transmissions (plain,
compressed and Mic-E positions, weather, messages with acks, an object, status, telemetry, a digipeated copy) FM-modulated
(3 kHz deviation) on 144.800 MHz. Everything is rendered from precomputed 48 kHz phase / amplitude arrays that are
interpolated at the requested sample instants, so any chunking of the stream gives the same samples.
"""
from __future__ import annotations

import math

import numpy as np

from .afsk import afsk_modulate
from .ax25 import encode_frame, hdlc_bits

AUDIO_RATE = 48000


# ------------------------------------------------------------------ info-field encoders

def _deg_min(v: float) -> tuple[int, int, int]:
    v = abs(v)
    d = int(v)
    m = (v - d) * 60.0
    mi = int(m)
    h = int(round((m - mi) * 100.0))
    if h == 100:
        mi, h = mi + 1, 0
    if mi == 60:
        d, mi = d + 1, 0
    return d, mi, h


def fmt_lat(lat: float) -> str:
    d, m, h = _deg_min(lat)
    return f"{d:02d}{m:02d}.{h:02d}{'N' if lat >= 0 else 'S'}"


def fmt_lon(lon: float) -> str:
    d, m, h = _deg_min(lon)
    return f"{d:03d}{m:02d}.{h:02d}{'E' if lon >= 0 else 'W'}"


def info_position(lat: float, lon: float, table: str = "/", code: str = ">", comment: str = "", *, course=None,
                  speed_kn=None, alt_ft=None, messaging: bool = False, timestamp: str | None = None) -> str:
    s = ("@" if messaging else "/") + timestamp if timestamp else ("=" if messaging else "!")
    s += fmt_lat(lat) + table + fmt_lon(lon) + code
    if course is not None and speed_kn is not None:
        s += f"{int(course) % 360:03d}/{int(speed_kn):03d}"
    if alt_ft is not None:
        comment = f"/A={int(alt_ft):06d}" + comment
    return s + comment


def b91(v: int, n: int) -> str:
    out = []
    for _ in range(n):
        v, r = divmod(v, 91)
        out.append(chr(33 + r))
    return "".join(reversed(out))


def info_compressed(lat: float, lon: float, table: str = "/", code: str = ">", comment: str = "", *, course=None,
                    speed_kn=None, messaging: bool = False) -> str:
    y = int(round(380926 * (90.0 - lat)))
    x = int(round(190463 * (180.0 + lon)))
    if course is not None and speed_kn is not None:
        c = chr(33 + int(course) // 4 % 90)
        s = chr(33 + int(round(math.log(max(speed_kn, 0) + 1.0) / math.log(1.08))))
        t = chr(33 + 0x20 + (3 << 3) + 2)        # current fix, RMC source, compressed origin
    else:
        c, s, t = " ", " ", chr(33)
    return ("=" if messaging else "!") + table + b91(y, 4) + b91(x, 4) + code + c + s + t + comment


def mice(lat: float, lon: float, speed_kn: float = 0, course: float = 0, table: str = "/", code: str = ">",
         msg: int = 7, comment: str = "", alt_m: int | None = None, custom: bool = False) -> tuple[str, str]:
    """Mic-E encode: returns ``(destination, info)``. ``msg`` is the 3-bit message code (7 = Off Duty ... 0 = Emergency)."""
    d, mi, h = _deg_min(lat)
    digits = [d // 10, d % 10, mi // 10, mi % 10, h // 10, h % 10]
    mbits = [(msg >> 2) & 1, (msg >> 1) & 1, msg & 1]
    base = "A" if custom else "P"
    dest = []
    for i in range(6):
        bit = mbits[i] if i < 3 else 0
        if i == 3:
            bit = 1 if lat >= 0 else 0
        elif i == 4:
            bit = 1 if _lon_offset(lon)[0] else 0
        elif i == 5:
            bit = 1 if lon < 0 else 0
        dest.append(chr(ord(base) + digits[i]) if bit else str(digits[i]))
    off, raw = _lon_offset(lon)
    ld, lm, lh = _deg_min(lon)
    sp = int(round(speed_kn))
    co = int(round(course)) % 360
    info = ("`" + chr(raw + 28) + chr((lm if lm >= 10 else lm + 60) + 28) + chr(lh + 28) + chr(sp // 10 + 28)
            + chr((sp % 10) * 10 + co // 100 + 28) + chr(co % 100 + 28) + code + table)
    if alt_m is not None:
        info += b91(int(alt_m) + 10000, 3) + "}"
    return "".join(dest), info + comment


def _lon_offset(lon: float) -> tuple[bool, int]:
    d = _deg_min(lon)[0]
    if d <= 9:
        return True, d + 90
    if d <= 99:
        return False, d
    if d <= 109:
        return True, d - 20
    return True, d - 100


def info_weather(lat: float, lon: float, *, wind_dir: int, wind_mph: int, gust_mph: int, temp_f: int, rain_1h: int = 0,
                 rain_24h: int = 0, rain_mid: int = 0, humidity: int = 50, baro_dpa: int = 10130, timestamp: str = "092345z",
                 software: str = "dsWX") -> str:
    hum = 0 if humidity >= 100 else humidity
    return (f"@{timestamp}{fmt_lat(lat)}/{fmt_lon(lon)}_{wind_dir:03d}/{wind_mph:03d}g{gust_mph:03d}t{temp_f:03d}"
            f"r{rain_1h:03d}p{rain_24h:03d}P{rain_mid:03d}h{hum:02d}b{baro_dpa:05d}{software}")


def info_message(to: str, text: str, msgno: str | None = None) -> str:
    return f":{to:<9.9}:{text}" + (f"{{{msgno}" if msgno else "")


def info_ack(to: str, msgno: str, kind: str = "ack") -> str:
    return f":{to:<9.9}:{kind}{msgno}"


def info_object(name: str, lat: float, lon: float, table: str = "/", code: str = ">", comment: str = "", *, live: bool = True,
                timestamp: str = "092345z") -> str:
    return f";{name:<9.9}{'*' if live else '_'}{timestamp}{fmt_lat(lat)}{table}{fmt_lon(lon)}{code}{comment}"


def info_item(name: str, lat: float, lon: float, table: str = "\\", code: str = "-", comment: str = "") -> str:
    return f"){name[:9]}!{fmt_lat(lat)}{table}{fmt_lon(lon)}{code}{comment}"


def info_telemetry(seq: int, analog, digital: str = "00000000", comment: str = "") -> str:
    a = ",".join(f"{int(v):03d}" for v in analog)
    return f"T#{seq:03d},{a},{digital}{comment}"


def info_status(text: str) -> str:
    return ">" + text


# ------------------------------------------------------------------ demo traffic

DEMO_FREQ_HZ = 144.8e6
DEMO_DEV_HZ = 3000.0
CYCLE_S = 60.0
_CENTER = (40.4168, -3.7038)          # Madrid (fictional receiver area)


def _loop(t: float, cx: float, cy: float, r: float, period: float = 60.0):
    """Position and velocity (knots, deg) of a vehicle driving a circle; closes after ``period`` s."""
    a = 2 * math.pi * t / period
    lat, lon = cx + r * math.sin(a), cy + 1.3 * r * math.cos(a)
    vn = r * math.cos(a) * 2 * math.pi / period * 111320.0 / 1852.0 * 60  # m/s -> kn scaled x60 (60 s loop is a time-lapse)
    ve = -1.3 * r * math.sin(a) * 2 * math.pi / period * 111320.0 * math.cos(math.radians(cx)) / 1852.0 * 60
    return lat, lon, math.hypot(vn, ve), (math.degrees(math.atan2(ve, vn)) + 360) % 360


def demo_script() -> list[dict]:
    """The 60 s program: dicts with ``t`` (s), ``src``, ``dst``, ``path``, ``info``, RF ``amp``, carrier ``off`` (Hz), ``dev_scale``."""
    s: list[dict] = []

    def add(t, src, dst, path, info, amp, off=0.0, dev=1.0, ppm=0.0):
        s.append(dict(t=t, src=src, dst=dst, path=path, info=info, amp=amp, off=off, dev=dev, ppm=ppm))

    lat, lon, v, c = _loop(2.0, 40.45, -3.70, 0.04)
    p1 = info_position(lat, lon, "/", ">", "Madrid-Segovia route", course=c, speed_kn=min(v, 80), alt_ft=2100, messaging=True)
    add(2.0, "EA4XYZ-9", "APRS", ["WIDE1-1*", "WIDE2-1"], p1, 0.18, 350.0, 1.0, 120)
    add(3.3, "EA4XYZ-9", "APRS", ["EA4DIG-1*", "WIDE2-1"], p1, 0.30, -400.0, 0.9, -80)      # digipeated copy
    add(6.5, "EB1ABC-7", "APRS", ["WIDE2-1"],
        info_compressed(40.52, -3.88, "/", "k", "Support truck", course=252, speed_kn=36), 0.06, -900.0, 1.1, 300)
    lat, lon, v, c = _loop(11.0, 40.35, -3.55, 0.03)
    dst, info = mice(lat, lon, min(v, 90), c, "/", "j", msg=6, comment="Mic-E on the road", alt_m=640)
    add(11.0, "EA4MIC-9", dst, ["WIDE1-1*"], info, 0.22, 700.0, 1.0, -200)
    add(15.5, "EC4WX-13", "APRS", ["WIDE2-1"],
        info_weather(40.50, -3.66, wind_dir=220, wind_mph=4, gust_mph=9, temp_f=77, rain_1h=0, rain_24h=12, rain_mid=3,
                     humidity=48, baro_dpa=10135), 0.10, 0.0, 0.8, 50)
    add(20.0, "EA4XYZ-9", "APRS", ["WIDE1-1*"], info_message("EB1ABC-7", "Hello from the road, do you copy?", "12"), 0.18, 350.0, 1.0, 120)
    add(22.6, "EB1ABC-7", "APRS", ["WIDE2-1"], info_ack("EA4XYZ-9", "12"), 0.06, -900.0, 1.1, 300)
    add(25.0, "EB1ABC-7", "APRS", ["WIDE2-1"], info_message("EA4XYZ-9", "Copy you 5/9, QSL", "7"), 0.06, -900.0, 1.1, 300)
    add(27.6, "EA4XYZ-9", "APRS", ["WIDE1-1*"], info_ack("EB1ABC-7", "7"), 0.18, 350.0, 1.0, 120)
    add(31.0, "EA4NET", "APRS", ["WIDE1-1*", "WIDE2-1"],
        info_object("LEADER", 40.41, -3.69, "/", "c", "Command post", live=True), 0.14, 150.0, 1.0, 0)
    add(35.0, "EA4DIG-1", "APRS", [],
        info_position(40.5, -3.67, "/", "#", "PHG5630Digipeater Madrid North"), 0.28, -50.0, 1.0, 0)
    add(40.0, "EA4NET", "APRS", ["WIDE2-1"], info_status("Emergency net 144.800 - net 21:00 local"), 0.14, 150.0, 1.0, 0)
    add(44.0, "EC4WX-13", "APRS", ["WIDE2-1"], info_telemetry(1, [128, 77, 20, 3, 255], "10100000", ""), 0.10, 0.0, 0.8, 50)
    lat, lon, v, c = _loop(47.0, 40.45, -3.70, 0.04)
    add(47.0, "EA4XYZ-9", "APRS", ["WIDE1-1*", "WIDE2-1"],
        info_compressed(lat, lon, "/", ">", "On the move", course=c, speed_kn=min(v, 80), messaging=True), 0.18, 350.0, 1.0, 120)
    add(51.0, "EB1ABC-7", "APRS", ["WIDE2-1"], info_position(40.50, -3.84, "/", "k", "QRV from the repeater", messaging=True), 0.06, -900.0, 1.1, 300)
    lat, lon, v, c = _loop(55.5, 40.35, -3.55, 0.03)
    dst, info = mice(lat, lon, min(v, 90), c, "/", "j", msg=6, comment="Mic-E on the road", alt_m=655)
    add(55.5, "EA4MIC-9", dst, ["WIDE1-1*"], info, 0.22, 700.0, 1.0, -200)
    return s


class AprsDemo:
    """Synthetic 144.800 MHz APRS channel (see the module docstring)."""

    def __init__(self, freq_hz: float = DEMO_FREQ_HZ, dev_hz: float = DEMO_DEV_HZ, script: list[dict] | None = None) -> None:
        self.freq_hz, self.dev_hz = float(freq_hz), float(dev_hz)
        self.script = script if script is not None else demo_script()
        self.K = int(CYCLE_S * AUDIO_RATE)
        self._amp: np.ndarray | None = None
        self._theta: np.ndarray | None = None
        self._act: np.ndarray | None = None
        self.frames: list[bytes] = []

    def _build(self) -> None:
        K = self.K
        amp = np.zeros(K + 1, np.float32)
        th = np.zeros(K + 1, np.float32)
        self.frames = []
        ramp = int(0.004 * AUDIO_RATE)
        for tx in self.script:
            fr = encode_frame(tx["src"], tx["dst"], tx["path"], tx["info"])
            self.frames.append(fr)
            audio = afsk_modulate(hdlc_bits(fr, preamble_flags=34, tail_flags=3), AUDIO_RATE, amp=1.0,
                                  baud_ppm=tx["ppm"], lead_s=0.0, tail_s=0.05)
            n = len(audio)
            k0 = int(round(tx["t"] * AUDIO_RATE))
            n = min(n, K - k0)
            ph = np.cumsum(2 * np.pi * (self.dev_hz * tx["dev"] * audio[:n].astype(np.float64) + tx["off"]) / AUDIO_RATE)
            th[k0:k0 + n] = ph
            env = np.full(n, tx["amp"], np.float32)
            env[:ramp] *= np.linspace(0, 1, ramp, dtype=np.float32)
            env[-ramp:] *= np.linspace(1, 0, ramp, dtype=np.float32)
            amp[k0:k0 + n] = env
        th[K] = th[0]
        amp[K] = amp[0]
        self._amp, self._theta = amp, th
        self._act = np.concatenate(([0], np.cumsum(amp > 0)))

    def render(self, center_hz: float, fs: float, idx: np.ndarray):
        off = self.freq_hz - center_hz
        if abs(off) > fs / 2 - 8000.0:
            return None
        if self._amp is None:
            self._build()
        K = self.K
        pos = np.mod(idx * (AUDIO_RATE / fs), K)
        k0, k1 = int(pos[0]), int(pos[-1]) + 2
        if k1 <= K and pos[-1] >= pos[0] and self._act[min(k1, K)] - self._act[k0] == 0:
            return None
        i0 = np.minimum(pos.astype(np.int64), K - 1)
        fr = (pos - i0).astype(np.float32)
        a = self._amp[i0] * (1 - fr) + self._amp[i0 + 1] * fr
        th = self._theta[i0] * (1 - fr) + self._theta[i0 + 1] * fr
        carrier = 2 * np.pi * (np.mod(off * idx, fs) / fs)
        return (a * np.exp(1j * (carrier + th))).astype(np.complex64)
