"""APRS information-field parser (APRS 1.0.1) on top of ``ax25.parse_frame``.

``parse_aprs(fr)`` takes the AX.25 dict (``src``, ``dst``, ``path``, ``info`` bytes) and returns a JSON-serialisable dict::

    {"type": "position|mic-e|object|item|message|status|telemetry|weather|nmea|capabilities|query|thirdparty|unknown",
     "lat","lon","symbol" ("/>"), "symbol_name", "course" (deg), "speed_kmh", "altitude_m", "comment", "phg", "range_km",
     "timestamp", "messaging", "compressed", "ambiguity", "mice_message", "weather": {...}, "message": {...}, ...}

Only fields that were found are present. Units: degrees, km/h, metres, hPa, deg C, mm.
"""
from __future__ import annotations

import math
import re

KN_TO_KMH = 1.852
MPH_TO_KMH = 1.609344
FT_TO_M = 0.3048

# ------------------------------------------------------------------ symbols

_PRIMARY = {
    "!": "Police", "#": "Digipeater", "$": "Phone", "%": "DX cluster", "&": "HF gateway", "'": "Small aircraft",
    "(": "Mobile satellite station", ")": "Wheelchair", "*": "Snowmobile", "+": "Red Cross", ",": "Boy Scouts",
    "-": "House (QTH)", ".": "X", "/": "Red dot", ":": "Fire", ";": "Campground", "<": "Motorcycle",
    "=": "Railroad engine", ">": "Car", "?": "File server", "@": "Hurricane", "A": "Aid station", "B": "BBS",
    "C": "Canoe", "E": "Eyeball", "F": "Farm vehicle", "G": "Grid square", "H": "Hotel", "I": "TCP/IP",
    "K": "School", "M": "MacAPRS", "N": "NTS station", "O": "Balloon", "P": "Police", "R": "Recreational vehicle",
    "S": "Space shuttle", "T": "SSTV", "U": "Bus", "V": "ATV", "W": "Weather service", "X": "Helicopter",
    "Y": "Yacht", "[": "Person", "\\": "DF triangle", "]": "Post office", "^": "Large aircraft",
    "_": "Weather station", "`": "Dish antenna", "a": "Ambulance", "b": "Bicycle", "c": "Incident command post",
    "d": "Fire department", "e": "Horse", "f": "Fire truck", "g": "Glider", "h": "Hospital", "i": "IOTA",
    "j": "Jeep", "k": "Truck", "l": "Laptop", "m": "Mic-E repeater", "n": "Node", "o": "EOC", "p": "Rover",
    "q": "Grid square", "r": "Antenna", "s": "Ship", "t": "Truck stop", "u": "Truck (18 wheeler)", "v": "Van",
    "w": "Water station", "x": "xAPRS", "y": "Yagi at QTH", "z": "Shelter",
}
for _d in "0123456789":
    _PRIMARY[_d] = "Numbered circle " + _d
_ALTERNATE = {
    "#": "Digipeater (overlay)", "&": "Gateway", "'": "Crash site", "-": "House (HF)", "0": "Circle (overlay)",
    ">": "Car (overlay)", "A": "Box", "W": "Weather service (overlay)", "_": "Weather station (overlay)",
    "^": "Aircraft (overlay)", "a": "ARES/RACES", "k": "SUV", "n": "Node (overlay)", "s": "Boat (overlay)",
    "u": "Truck (overlay)", "v": "Van (overlay)", "j": "Jeep", "h": "Ham store", "r": "Restrooms", "z": "Shelter",
    "i": "Information", "$": "Bank", "%": "Power plant", "(": "Cloud", ")": "Firewall", "*": "Snow", "+": "Church",
    ",": "Girl Scouts", ".": "Ambiguous", "/": "Waypoint", ":": "Hail", ";": "Park", "<": "Advisory",
    "=": "APRStt", "?": "Info kiosk", "@": "Hurricane", "!": "Emergency", "\"": "Cloudy", "B": "Blowing snow",
    "C": "Coast Guard", "D": "Drizzle", "E": "Smoke", "F": "Freezing rain", "G": "Snow shower", "H": "Haze",
    "I": "Rain shower", "J": "Lightning", "K": "Kenwood", "L": "Lighthouse", "M": "MARS", "N": "Navigation buoy",
    "O": "Rocket", "P": "Parking", "Q": "Earthquake", "R": "Restaurant", "S": "Satellite", "T": "Thunderstorm",
    "U": "Sunny", "V": "VORTAC", "X": "Pharmacy", "Y": "Yacht club", "Z": "Walmart",
}


def symbol_name(table: str, code: str) -> str:
    if table == "/":
        return _PRIMARY.get(code, f"Symbol /{code}")
    return _ALTERNATE.get(code, _PRIMARY.get(code, f"Symbol {table}{code}"))


# ------------------------------------------------------------------ helpers

def _b91(s: str) -> int:
    v = 0
    for ch in s:
        v = v * 91 + (ord(ch) - 33)
    return v


_RE_ALT = re.compile(r"/A=(-?\d{6})")
_RE_DAO = re.compile(r"!([A-Za-z])(.)(.)!")
_RE_PHG = re.compile(r"^PHG(\d)(\d)(\d)(\d)")
_RE_RNG = re.compile(r"^RNG(\d{4})")
_RE_CSE = re.compile(r"^(\d{3})/(\d{3})")
_RE_PLAIN = re.compile(r"^(\d{2})([\d ]{2})\.([\d ]{2})([NS])(.)(\d{3})([\d ]{2})\.([\d ]{2})([EW])(.)", re.S)
_RE_TS = re.compile(r"^(\d{6}[zh/]|\d{8})")
_WX_LEN = {"c": 3, "s": 3, "g": 3, "t": 3, "r": 3, "p": 3, "P": 3, "h": 2, "b": 5, "L": 3, "l": 3, "F": 3, "#": 3}


def _text(s: str) -> str:
    """Comment text: the info string was decoded as Latin-1 (1 byte = 1 char), try to recover UTF-8."""
    try:
        return s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


def _plain_position(m: re.Match) -> dict:
    d1, m1, h1, ns, tbl, d2, m2, h2, ew, code = m.groups()
    lat_s, lon_s = d1 + m1 + h1, d2 + m2 + h2
    amb = lat_s.count(" ")
    if amb >= 4 or lon_s.count(" ") >= 4:
        return {"ambiguity": 4, "symbol_table": tbl, "symbol_code": code}
    pos = lat_s.find(" ")

    def fill(s: str, k: int) -> str:
        i = s.find(" ")
        return s if i < 0 else s[:i] + ("5" if i == k else "0") + s[i + 1:].replace(" ", "0")
    lat_f = fill(lat_s, pos) if amb else lat_s
    lon_f = fill(lon_s, lon_s.find(" ")) if amb else lon_s
    lat = int(lat_f[:2]) + (int(lat_f[2:4]) + int(lat_f[4:6]) / 100.0) / 60.0
    lon = int(lon_f[:3]) + (int(lon_f[3:5]) + int(lon_f[5:7]) / 100.0) / 60.0
    out = {"lat": -lat if ns == "S" else lat, "lon": -lon if ew == "W" else lon,
           "symbol_table": tbl, "symbol_code": code}
    if amb:
        out["ambiguity"] = amb
    return out


def _compressed_position(s: str) -> tuple[dict, int] | None:
    """``s`` starts with the symbol table char; 13 characters in total."""
    if len(s) < 13:
        return None
    tbl, ys, xs, code, c, sp, t = s[0], s[1:5], s[5:9], s[9], s[10], s[11], s[12]
    if any(not 33 <= ord(ch) <= 124 for ch in ys + xs):
        return None
    out = {"lat": 90.0 - _b91(ys) / 380926.0, "lon": -180.0 + _b91(xs) / 190463.0,
           "symbol_table": tbl if tbl in "/\\" else "\\", "symbol_code": code, "compressed": True}
    if tbl not in "/\\":                           # overlay character (a-j stand for 0-9)
        out["overlay"] = str(ord(tbl) - ord("a")) if tbl in "abcdefghij" else tbl
    if c != " ":
        cv, sv = ord(c) - 33, ord(sp) - 33
        tb = ord(t) - 33
        if (tb >> 3) & 3 == 2:                       # GGA source: cs is the altitude
            out["altitude_m"] = round(1.002 ** (cv * 91 + sv) * FT_TO_M, 1)
        elif 0 <= cv <= 89:
            out["course"] = cv * 4
            out["speed_kmh"] = round((1.08 ** sv - 1.0) * KN_TO_KMH, 1)
        elif c == "{":
            out["range_km"] = round(2.0 * 1.08 ** sv * 1.609344, 1)
    return out, 13


def _extension_and_comment(rest: str, out: dict) -> None:
    """Data extension (course/speed, PHG, RNG), altitude, DAO and the free-text comment."""
    m = _RE_PHG.match(rest)
    if m:
        p, h, g, d = (int(x) for x in m.groups())
        out["phg"] = {"power_w": p * p, "height_m": round(10 * 2 ** h * FT_TO_M, 1), "gain_dbi": g,
                      "directivity_deg": None if d == 0 else d * 45}
        rest = rest[7:]
    else:
        m = _RE_RNG.match(rest)
        if m:
            out["range_km"] = round(int(m.group(1)) * 1.609344, 1)
            rest = rest[7:]
        else:
            m = _RE_CSE.match(rest)
            if m:
                c, s = int(m.group(1)), int(m.group(2))
                if 0 <= c <= 360 and "course" not in out:
                    out["course"] = c
                    out["speed_kmh"] = round(s * KN_TO_KMH, 1)
                rest = rest[7:]
    m = _RE_ALT.search(rest)
    if m:
        out["altitude_m"] = round(int(m.group(1)) * FT_TO_M, 1)
        rest = rest[:m.start()] + rest[m.end():]
    m = _RE_DAO.search(rest)
    if m and "lat" in out:
        kind, a, b = m.groups()
        try:
            if kind.islower():
                da, db = (ord(a) - 33) / 91.0 / 100.0 / 60.0, (ord(b) - 33) / 91.0 / 100.0 / 60.0
            elif kind.isupper() and a.isdigit() and b.isdigit():
                da, db = int(a) / 1000.0 / 60.0, int(b) / 1000.0 / 60.0
            else:
                raise ValueError
            out["lat"] += da if out["lat"] >= 0 else -da
            out["lon"] += db if out["lon"] >= 0 else -db
            rest = rest[:m.start()] + rest[m.end():]
        except ValueError:
            pass
    rest = rest.strip()
    if rest:
        out["comment"] = _text(rest)


def _finish_symbol(out: dict) -> None:
    t, c = out.get("symbol_table"), out.get("symbol_code")
    if t and c:
        out["symbol"] = t + c
        out["symbol_name"] = symbol_name("/" if t == "/" else "\\", c)


# ------------------------------------------------------------------ weather

def _parse_weather(s: str, out: dict) -> dict:
    wx: dict = {}
    s = s.strip()
    m = re.match(r"^(\d{3}|\.{3}| {3})/(\d{3}|\.{3}| {3})", s)
    if m:                                               # position-report form: DIR/SPEED first
        if m.group(1).isdigit():
            wx["wind_dir"] = int(m.group(1))
        if m.group(2).isdigit():
            wx["wind_speed_kmh"] = round(int(m.group(2)) * MPH_TO_KMH, 1)
        s = s[7:]
    pos = 0
    i = 0
    while i < len(s):
        k = s[i]
        n = _WX_LEN.get(k)
        v = s[i + 1:i + 1 + n] if n else ""
        if not n or len(v) != n or not re.fullmatch(r"-?\d+|\.+| +", v):
            break
        i += 1 + n
        pos = i
        if not re.fullmatch(r"-?\d+", v):
            continue
        x = int(v)
        if k == "c":
            wx["wind_dir"] = x
        elif k == "s" and "wind_speed_kmh" not in wx:
            wx["wind_speed_kmh"] = round(x * MPH_TO_KMH, 1)
        elif k == "s":
            wx["snow_mm"] = round(x * 25.4, 1)
        elif k == "g":
            wx["gust_kmh"] = round(x * MPH_TO_KMH, 1)
        elif k == "t":
            wx["temp_c"] = round((x - 32) * 5.0 / 9.0, 1)
        elif k == "r":
            wx["rain_1h_mm"] = round(x * 0.254, 1)
        elif k == "p":
            wx["rain_24h_mm"] = round(x * 0.254, 1)
        elif k == "P":
            wx["rain_midnight_mm"] = round(x * 0.254, 1)
        elif k == "h":
            wx["humidity"] = 100 if x == 0 else x
        elif k == "b":
            wx["pressure_hpa"] = round(x / 10.0, 1)
        elif k == "L":
            wx["luminosity"] = x
        elif k == "l":
            wx["luminosity"] = x + 1000
    tail = s[pos:].strip()
    if tail:
        out["comment"] = tail
    return wx


# ------------------------------------------------------------------ Mic-E

_MICE_MSG_STD = ["Emergency", "Priority", "Special", "Committed", "Returning", "In Service", "En Route", "Off Duty"]
_MICE_MSG_CUSTOM = ["Emergency", "Custom 6", "Custom 5", "Custom 4", "Custom 3", "Custom 2", "Custom 1", "Custom 0"]


def _parse_mice(dst: str, info: str) -> dict | None:
    if len(info) < 9 or len(dst) < 6:
        return None
    d = dst[:6].upper()
    digits, bits, custom, standard = [], [], False, False
    for i, ch in enumerate(d):
        if "0" <= ch <= "9":
            v, b = ord(ch) - 48, 0
        elif "A" <= ch <= "J":
            v, b, custom = ord(ch) - 65, 1, True
        elif ch in "KL":
            v, b = 0, 1 if ch == "K" else 0
            custom = custom or ch == "K"
        elif "P" <= ch <= "Y":
            v, b, standard = ord(ch) - 80, 1, True
        elif ch == "Z":
            v, b, standard = 0, 1, True
        else:
            return None
        digits.append(v)
        bits.append(b)
    amb = sum(1 for ch in d[:6] if ch in "KLZ")
    north = d[3] in "PQRSTUVWXYZ"
    lon_off = d[4] in "PQRSTUVWXYZ"
    west = d[5] in "PQRSTUVWXYZ"
    lat = digits[0] * 10 + digits[1] + (digits[2] * 10 + digits[3] + (digits[4] * 10 + digits[5]) / 100.0) / 60.0
    if not north:
        lat = -lat
    try:
        deg = ord(info[1]) - 28 + (100 if lon_off else 0)
        if 180 <= deg <= 189:
            deg -= 80
        elif 190 <= deg <= 199:
            deg -= 190
        mn = ord(info[2]) - 28
        if mn >= 60:
            mn -= 60
        hu = ord(info[3]) - 28
        sp, dc, se = ord(info[4]) - 28, ord(info[5]) - 28, ord(info[6]) - 28
    except (IndexError, TypeError):
        return None
    if not (0 <= mn < 60 and 0 <= hu < 100 and 0 <= deg <= 180):
        return None
    lon = deg + (mn + hu / 100.0) / 60.0
    if west:
        lon = -lon
    speed = sp * 10 + dc // 10
    if speed >= 800:
        speed -= 800
    course = (dc % 10) * 100 + se
    if course >= 400:
        course -= 400
    out = {"lat": lat, "lon": lon, "symbol_code": info[7], "symbol_table": info[8], "speed_kmh": round(speed * KN_TO_KMH, 1),
           "mice_message": (_MICE_MSG_CUSTOM if (custom and not standard) else _MICE_MSG_STD)[bits[0] * 4 + bits[1] * 2 + bits[2]]}
    if course:
        out["course"] = course
    if amb:
        out["ambiguity"] = amb
    rest = info[9:]
    m = re.search(r"(.{3})\}", rest)
    if m and all(33 <= ord(c) <= 124 for c in m.group(1)):
        out["altitude_m"] = _b91(m.group(1)) - 10000
        rest = rest[:m.start()] + rest[m.end():]
    rest = rest.strip()
    if rest[:1] in (">", "]") and len(rest) >= 1:        # Kenwood / Yaesu radio type markers
        out["radio"] = {">": "Kenwood", "]": "Kenwood"}[rest[0]]
        rest = rest[1:]
    rest = rest.strip("\r\n ")
    if rest:
        out["comment"] = _text(rest)
    return out


# ------------------------------------------------------------------ message / telemetry / objects

def _parse_message(body: str) -> dict:
    to = body[:9].strip()
    text = body[10:] if len(body) > 10 and body[9] == ":" else ""
    msg: dict = {"to": to}
    m = re.match(r"^(ack|rej)(\w{1,5})\s*$", text)
    if m:
        msg["kind"] = m.group(1)
        msg["id"] = m.group(2)
        return msg
    m = re.search(r"\{(\w{1,5})(?:\}(\w{0,5}))?$", text)
    if m:
        msg["id"] = m.group(1)
        text = text[:m.start()]
    msg["kind"] = "bulletin" if re.match(r"^(BLN|NWS|SKY|CWA|BUL)", to.upper()) else "message"
    msg["text"] = _text(text)
    return msg


def _parse_telemetry(body: str) -> dict | None:
    m = re.match(r"^#(\w+),(\d{1,3}),(\d{1,3}),(\d{1,3}),(\d{1,3}),(\d{1,3})(?:,([01]{8}))?(.*)$", body)
    if not m:
        return None
    t = {"seq": m.group(1), "analog": [int(m.group(i)) for i in range(2, 7)]}
    if m.group(7):
        t["digital"] = m.group(7)
    if m.group(8).strip(", "):
        t["comment"] = m.group(8).strip(", ")
    return t


def _position_from(s: str, out: dict, allow_compressed: bool = True) -> int | None:
    """Parse a position (plain or compressed) at the start of ``s`` into ``out``; returns characters consumed."""
    m = _RE_PLAIN.match(s)
    if m:
        out.update(_plain_position(m))
        return m.end()
    if allow_compressed and s[:1] and (s[0] in "/\\" or s[0].isalpha()) and len(s) >= 13:
        r = _compressed_position(s)
        if r:
            out.update(r[0])
            return r[1]
    return None


def _parse_nmea(line: str) -> dict | None:
    f = line.split("*")[0].split(",")
    try:
        if f[0].endswith("GGA") and len(f) > 9:
            lat, lon = _nmea_ll(f[2], f[3], f[4], f[5])
            out = {"lat": lat, "lon": lon}
            if f[9]:
                out["altitude_m"] = float(f[9])
            return out
        if f[0].endswith("RMC") and len(f) > 8:
            lat, lon = _nmea_ll(f[3], f[4], f[5], f[6])
            out = {"lat": lat, "lon": lon}
            if f[7]:
                out["speed_kmh"] = round(float(f[7]) * KN_TO_KMH, 1)
            if f[8]:
                out["course"] = round(float(f[8]))
            return out
        if f[0].endswith("GLL") and len(f) > 4:
            lat, lon = _nmea_ll(f[1], f[2], f[3], f[4])
            return {"lat": lat, "lon": lon}
    except (ValueError, IndexError):
        return None
    return None


def _nmea_ll(lat: str, ns: str, lon: str, ew: str) -> tuple[float, float]:
    la = int(lat[:2]) + float(lat[2:]) / 60.0
    lo = int(lon[:3]) + float(lon[3:]) / 60.0
    return (-la if ns == "S" else la), (-lo if ew == "W" else lo)


# ------------------------------------------------------------------ entry point

def parse_aprs(fr: dict) -> dict:
    """Decode the APRS payload of a parsed AX.25 frame."""
    raw: bytes = fr.get("info") or b""
    info = raw.decode("latin-1")
    out: dict = {"type": "unknown"}
    if not info:
        return out
    dti, body = info[0], info[1:]
    try:
        if dti in "!=/@":
            out["messaging"] = dti in "=@"
            if dti in "/@":
                m = _RE_TS.match(body)
                if m:
                    out["timestamp"] = m.group(1)
                    body = body[m.end():]
                else:
                    out["type"] = "unknown"
                    return out
            n = _position_from(body, out)
            if n is None:
                if body.startswith("$"):
                    return _nmea(out, body)
                return out
            out["type"] = "position"
            rest = body[n:]
            if out.get("symbol_code") == "_":                # weather station: the "comment" is the weather report
                wx = _parse_weather(rest, out)
                if wx:
                    out["weather"] = wx
                    out["type"] = "weather"
            elif rest:
                _extension_and_comment(rest, out)
        elif dti in "`'":
            r = _parse_mice(fr.get("dst", ""), info)
            if r is None:
                return out
            out.update(r)
            out["type"] = "mic-e"
            out["mice_current"] = dti == "`"
        elif dti == "_":
            m = re.match(r"^(\d{8})(.*)$", body, re.S)
            if m:
                out["timestamp"] = m.group(1)
                wx = _parse_weather(m.group(2), out)
                if wx:
                    out["weather"], out["type"] = wx, "weather"
        elif dti == ":":
            out["message"] = _parse_message(body)
            out["type"] = "message"
        elif dti == ";":
            m = re.match(r"^(.{9})([*_])(.*)$", body, re.S)
            if m:
                out["object"] = {"name": m.group(1).strip(), "live": m.group(2) == "*"}
                rest = m.group(3)
                t = _RE_TS.match(rest)
                if t:
                    out["timestamp"] = t.group(1)
                    rest = rest[t.end():]
                n = _position_from(rest, out)
                if n is not None:
                    out["type"] = "object"
                    if out.get("symbol_code") == "_":
                        wx = _parse_weather(rest[n:], out)
                        if wx:
                            out["weather"] = wx
                    else:
                        _extension_and_comment(rest[n:], out)
        elif dti == ")":
            m = re.match(r"^([^!_]{3,9})([!_])(.*)$", body, re.S)
            if m:
                out["object"] = {"name": m.group(1).strip(), "live": m.group(2) == "!"}
                n = _position_from(m.group(3), out)
                if n is not None:
                    out["type"] = "item"
                    _extension_and_comment(m.group(3)[n:], out)
        elif dti == ">":
            m = re.match(r"^(\d{6}z)(.*)$", body, re.S)
            if m:
                out["timestamp"] = m.group(1)
                body = m.group(2)
            out["type"] = "status"
            out["comment"] = _text(body.strip())
        elif dti == "T" and body.startswith("#"):
            t = _parse_telemetry(body)
            if t:
                out["telemetry"], out["type"] = t, "telemetry"
        elif dti == "$":
            return _nmea(out, info)
        elif dti == "<":
            out["type"] = "capabilities"
            out["comment"] = _text(body.strip())
        elif dti == "?":
            out["type"] = "query"
            out["comment"] = _text(body.strip())
        elif dti == "}":
            out["type"] = "thirdparty"
            out["comment"] = _text(body.strip())
    except (ValueError, IndexError):
        out["type"] = "unknown"
    _finish_symbol(out)
    return out


def _nmea(out: dict, line: str) -> dict:
    r = _parse_nmea(line)
    if r:
        out.update(r)
        out["type"] = "nmea"
        out["comment"] = line.strip()[:80]
        out["symbol_table"], out["symbol_code"] = "/", ">"
        _finish_symbol(out)
    return out


def distance_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    """Great-circle distance (km) and initial bearing (deg) from point 1 to point 2."""
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    d = 2 * r * math.asin(min(1.0, math.sqrt(a)))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return d, (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
