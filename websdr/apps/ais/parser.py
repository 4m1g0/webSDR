"""AIS messages (ITU-R M.1371-5): message bits <-> NMEA !AIVDM sentences, and bits -> dict of fields.

``parse(bits)`` returns ``None`` for something that is not a plausible message, else ``{"type", "mmsi", ...}`` with only the
fields the message has.  "Not available" values are ``None``.  Units: degrees, knots, metres.
"""
from __future__ import annotations

from functools import reduce

SIXBIT = "@ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_ !\"#$%&'()*+,-./0123456789:;<=>?"
MAX_PAYLOAD = 60                        # characters per sentence (82 in all)

NAV_STATUS = ("Under way using engine", "At anchor", "Not under command", "Restricted manoeuvrability", "Constrained by her draught",
              "Moored", "Aground", "Engaged in fishing", "Under way sailing", "Reserved (HSC)", "Reserved (WIG)",
              "Towing astern", "Pushing ahead / towing alongside", "Reserved", "AIS-SART active", None)
EPFD = (None, "GPS", "GLONASS", "GPS + GLONASS", "Loran-C", "Chayka", "Integrated navigation", "Surveyed", "Galileo")
AID_TYPES = ("Aid to navigation", "Reference point", "RACON", "Fixed structure off shore", "Emergency wreck marking buoy",
             "Light, without sectors", "Light, with sectors", "Leading light front", "Leading light rear", "Beacon, cardinal N",
             "Beacon, cardinal E", "Beacon, cardinal S", "Beacon, cardinal W", "Beacon, port hand", "Beacon, starboard hand",
             "Beacon, preferred channel port hand", "Beacon, preferred channel starboard hand", "Beacon, isolated danger",
             "Beacon, safe water", "Beacon, special mark", "Cardinal mark N", "Cardinal mark E", "Cardinal mark S",
             "Cardinal mark W", "Port hand mark", "Starboard hand mark", "Preferred channel port hand",
             "Preferred channel starboard hand", "Isolated danger", "Safe water", "Special mark", "Light vessel / LANBY / rig")
_SHIP = {30: "Fishing", 31: "Towing", 32: "Towing (large)", 33: "Dredging", 34: "Diving", 35: "Military", 36: "Sailing",
         37: "Pleasure craft", 50: "Pilot vessel", 51: "Search and rescue", 52: "Tug", 53: "Port tender", 54: "Anti-pollution",
         55: "Law enforcement", 56: "Local vessel", 57: "Local vessel", 58: "Medical transport", 59: "Non-combatant"}
_SHIP_TENS = {2: "Wing in ground", 4: "High-speed craft", 6: "Passenger", 7: "Cargo", 8: "Tanker", 9: "Other"}

_MIDS = """201 Albania|202 Andorra|203 Austria|204 Azores (Portugal)|205 Belgium|206 Belarus|207 Bulgaria|208 Vatican City|
209,210,212 Cyprus|211,218 Germany|213 Georgia|214 Moldova|215,229,248,249,256 Malta|216 Armenia|219,220 Denmark|
224,225 Spain|226,227,228 France|230 Finland|231 Faroe Islands|232,233,234,235 United Kingdom|236 Gibraltar|237,239,240,241 Greece|
238 Croatia|242 Morocco|243 Hungary|244,245,246 Netherlands|247 Italy|250 Ireland|251 Iceland|252 Liechtenstein|253 Luxembourg|
254 Monaco|255 Madeira (Portugal)|257,258,259 Norway|261 Poland|262 Montenegro|263 Portugal|264 Romania|265,266 Sweden|
267 Slovakia|268 San Marino|269 Switzerland|270 Czechia|271 Turkey|272 Ukraine|273 Russia|274 North Macedonia|275 Latvia|
276 Estonia|277 Lithuania|278 Slovenia|279 Serbia|301 Anguilla|303 Alaska (USA)|304,305 Antigua and Barbuda|
306 Dutch Caribbean|307 Aruba|308,309,311 Bahamas|310 Bermuda|312 Belize|314 Barbados|316 Canada|319 Cayman Islands|
321 Costa Rica|323 Cuba|325 Dominica|327 Dominican Republic|329 Guadeloupe (France)|330 Grenada|331 Greenland|332 Guatemala|
334 Honduras|336 Haiti|338,366,367,368,369 United States|339 Jamaica|341 Saint Kitts and Nevis|343 Saint Lucia|345 Mexico|
347 Martinique (France)|348 Montserrat|350 Nicaragua|351,352,353,354,355,356,357,370,371,372,373,374 Panama|358 Puerto Rico|
359 El Salvador|361 Saint Pierre and Miquelon|362 Trinidad and Tobago|364 Turks and Caicos Islands|
375,376,377 Saint Vincent and the Grenadines|378 British Virgin Islands|379 US Virgin Islands|401 Afghanistan|403 Saudi Arabia|
405 Bangladesh|408 Bahrain|410 Bhutan|412,413,414 China|416 Taiwan|417 Sri Lanka|419 India|422 Iran|423 Azerbaijan|425 Iraq|
428 Israel|431,432 Japan|434 Turkmenistan|436 Kazakhstan|437 Uzbekistan|438 Jordan|440,441 South Korea|443 Palestine|
445 North Korea|447 Kuwait|450 Lebanon|451 Kyrgyzstan|453 Macao|455 Maldives|457 Mongolia|459 Nepal|461 Oman|463 Pakistan|
466 Qatar|468 Syria|470,471 United Arab Emirates|472 Tajikistan|473,475 Yemen|477 Hong Kong|478 Bosnia and Herzegovina|
501 Adelie Land (France)|503 Australia|506 Myanmar|508 Brunei|510 Micronesia|511 Palau|512 New Zealand|514,515 Cambodia|
516 Christmas Island|518 Cook Islands|520 Fiji|523 Cocos Islands|525 Indonesia|529 Kiribati|531 Laos|533 Malaysia|
536 Northern Mariana Islands|538 Marshall Islands|540 New Caledonia|542 Niue|544 Nauru|546 French Polynesia|548 Philippines|
550 Timor-Leste|553 Papua New Guinea|555 Pitcairn Islands|557 Solomon Islands|559 American Samoa|561 Samoa|
563,564,565,566 Singapore|567 Thailand|570 Tonga|572 Tuvalu|574 Vietnam|576,577 Vanuatu|578 Wallis and Futuna|
601 South Africa|603 Angola|605 Algeria|607 Saint Paul and Amsterdam Islands|608 Ascension Island|609 Burundi|610 Benin|
611 Botswana|612 Central African Republic|613 Cameroon|615 Congo|616 Comoros|617 Cabo Verde|618 Crozet Islands|
619 Ivory Coast|620 Comoros|621 Djibouti|622 Egypt|624 Ethiopia|625 Eritrea|626 Gabon|627 Ghana|629 Gambia|630 Guinea-Bissau|
631 Equatorial Guinea|632 Guinea|633 Burkina Faso|634 Kenya|635 Kerguelen Islands|636,637 Liberia|638 South Sudan|642 Libya|
644 Lesotho|645 Mauritius|647 Madagascar|649 Mali|650 Mozambique|654 Mauritania|655 Malawi|656 Niger|657 Nigeria|659 Namibia|
660 Reunion (France)|661 Rwanda|662 Sudan|663 Senegal|664 Seychelles|665 Saint Helena|666 Somalia|667 Sierra Leone|
668 Sao Tome and Principe|669 Eswatini|670 Chad|671 Togo|672 Tunisia|674,677 Tanzania|675 Uganda|676 DR Congo|678 Zambia|
679 Zimbabwe|701 Argentina|710 Brazil|720 Bolivia|725 Chile|730 Colombia|735 Ecuador|740 Falkland Islands|745 French Guiana|
750 Guyana|755 Paraguay|760 Peru|765 Suriname|770 Uruguay|775 Venezuela"""
MIDS = {int(m): name for ms, name in (e.strip().split(" ", 1) for e in _MIDS.split("|")) for m in ms.split(",")}

# message bits a real transmission of each type can have (checked by ``parse`` so that noise with a lucky CRC is dropped)
_LENGTHS = {1: (168, 168), 2: (168, 168), 3: (168, 168), 4: (168, 168), 5: (420, 426), 6: (88, 1008), 7: (72, 168), 8: (56, 1008),
            9: (168, 168), 10: (72, 72), 11: (168, 168), 12: (72, 1008), 13: (72, 168), 14: (40, 1008), 15: (88, 168),
            16: (96, 168), 17: (80, 816), 18: (168, 168), 19: (312, 312), 20: (72, 168), 21: (268, 368), 22: (168, 168),
            23: (160, 168), 24: (160, 168), 25: (40, 168), 26: (60, 1064), 27: (96, 168)}


# ------------------------------------------------------------------ NMEA

def checksum(body: str) -> str:
    return f"{reduce(lambda a, c: a ^ ord(c), body, 0):02X}"


def nmea(bits: str, channel: str = "", seq: int = 0) -> list[str]:
    """Message bits -> one or more !AIVDM sentences (``seq``: message id 0-9, only written in multi-part ones)."""
    fill = -len(bits) % 6
    b = bits + "0" * fill
    chars = "".join(chr(v + 48 if v < 40 else v + 56) for v in (int(b[i:i + 6], 2) for i in range(0, len(b), 6)))
    parts = [chars[i:i + MAX_PAYLOAD] for i in range(0, len(chars), MAX_PAYLOAD)] or [""]
    out = []
    for i, p in enumerate(parts, 1):
        body = f"AIVDM,{len(parts)},{i},{seq % 10 if len(parts) > 1 else ''},{channel},{p},{fill if i == len(parts) else 0}"
        out.append(f"!{body}*{checksum(body)}")
    return out


def from_nmea(sentences) -> str:
    """All the sentences of one message -> message bits."""
    out = ""
    for s in sentences:
        body, _, cs = s.strip().lstrip("!").partition("*")
        if checksum(body) != cs.upper():
            raise ValueError("bad NMEA checksum")
        f = body.split(",")
        for c in f[5]:
            v = ord(c) - 48
            v -= 8 if v > 40 else 0
            if not 0 <= v < 64:
                raise ValueError("bad payload character")
            out += f"{v:06b}"
        if f[6] not in ("", "0"):
            out = out[:-int(f[6])]
    return out


# ------------------------------------------------------------------ names

def country(mmsi: int) -> str | None:
    s = f"{mmsi:09d}"
    for prefix, at in (("111", 3), ("00", 2), ("0", 1), ("99", 2), ("98", 2), ("8", 1), ("97", None), ("", 0)):
        if s.startswith(prefix):
            return None if at is None else MIDS.get(int(s[at:at + 3]))


def kind(mmsi: int) -> str:
    """What the format of an MMSI says: ship, base, aton, aircraft, sart, mob, epirb, craft (of a parent ship), handheld, group."""
    s = f"{mmsi:09d}"
    for prefix, k in (("970", "sart"), ("972", "mob"), ("974", "epirb"), ("111", "aircraft"), ("99", "aton"), ("98", "craft"),
                      ("00", "base"), ("0", "group"), ("8", "handheld")):
        if s.startswith(prefix):
            return k
    return "ship"


def ship_type(code: int | None) -> str | None:
    if not code:
        return None
    if code in _SHIP:
        return _SHIP[code]
    name = _SHIP_TENS.get(code // 10)
    if name and 1 <= code % 10 <= 4 and code // 10 != 9:
        name += f", hazardous {'ABCD'[code % 10 - 1]}"
    return name or f"Type {code}"


# ------------------------------------------------------------------ fields

class _Bits:
    def __init__(self, bits: str) -> None:
        self.b = bits

    def u(self, at: int, n: int, na: int | None = None) -> int | None:
        s = self.b[at:at + n]
        if len(s) < n:
            return None
        v = int(s, 2)
        return None if v == na else v

    def s(self, at: int, n: int) -> int | None:
        v = self.u(at, n)
        return v - (1 << n) if v is not None and v >> (n - 1) else v

    def text(self, at: int, n: int) -> str | None:
        s = self.b[at:at + n]
        t = "".join(SIXBIT[int(s[i:i + 6], 2)] for i in range(0, len(s) - 5, 6))
        return t.split("@", 1)[0].strip() or None

    def flag(self, at: int) -> bool | None:
        v = self.u(at, 1)
        return None if v is None else bool(v)

    def pos(self, at: int, nlon: int = 28, scale: float = 600000.0) -> dict:
        lon, lat = self.s(at, nlon), self.s(at + nlon, nlon - 1)
        if lon is None or lat is None or abs(lon) > 180 * scale or abs(lat) > 90 * scale:
            return {"lat": None, "lon": None}                          # 181 / 91 degrees: not available
        return {"lat": round(lat / scale, 6), "lon": round(lon / scale, 6)}

    def course(self, at: int) -> float | None:
        v = self.u(at, 12)
        return v / 10 if v is not None and v < 3600 else None

    def speed(self, at: int) -> float | None:
        v = self.u(at, 10, 1023)
        return None if v is None else v / 10                           # 102.2: that or more

    def heading(self, at: int) -> int | None:
        v = self.u(at, 9)
        return v if v is not None and v < 360 else None

    def dims(self, at: int) -> dict:
        a, b, c, d = self.u(at, 9), self.u(at + 9, 9), self.u(at + 18, 6), self.u(at + 24, 6)
        if None in (a, b, c, d):
            return {}
        return {"dim": [a, b, c, d], "length": a + b or None, "beam": c + d or None}


def _rot(v: int | None) -> float | None:
    """Rate of turn in degrees per minute; +-127 (turning, no sensor: more than 5 deg / 30 s) -> +-10; -128 -> None."""
    if v is None or v == -128:
        return None
    if abs(v) == 127:
        return 10.0 if v > 0 else -10.0
    return round((abs(v) / 4.733) ** 2, 1) * (1 if v >= 0 else -1)


def _second(v: int | None) -> int | None:
    return v if v is not None and v < 60 else None


def _position_a(b: _Bits) -> dict:
    st = b.u(38, 4)
    return {"status": st, "status_text": NAV_STATUS[st], "turn": _rot(b.s(42, 8)), "speed": b.speed(50), "accuracy": b.flag(60),
            **b.pos(61), "course": b.course(116), "heading": b.heading(128), "second": _second(b.u(137, 6)), "raim": b.flag(148)}


def _base(b: _Bits) -> dict:
    y, mo, d, h, mi, s = (b.u(at, n) for at, n in ((38, 14), (52, 4), (56, 5), (61, 5), (66, 6), (72, 6)))
    ok = y and 1 <= mo <= 12 and d and h < 24 and mi < 60 and s < 60
    return {"utc": f"{y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:{s:02d}Z" if ok else None, "accuracy": b.flag(78), **b.pos(79),
            "epfd": _epfd(b.u(134, 4))}


def _epfd(v: int | None) -> str | None:
    return EPFD[v] if v is not None and v < len(EPFD) else None


def _static(b: _Bits) -> dict:
    mo, d, h, mi = b.u(274, 4), b.u(278, 5), b.u(283, 5), b.u(288, 6)
    eta = None
    if mi is not None and 1 <= mo <= 12 and d:
        eta = f"{mo:02d}-{d:02d}" + (f" {h:02d}:{mi:02d}" if h < 24 and mi < 60 else "")
    t, dr = b.u(232, 8), b.u(294, 8, 0)
    return {"imo": b.u(40, 30, 0), "callsign": b.text(70, 42), "name": b.text(112, 120), "ship_type": t, "ship_type_text": ship_type(t),
            **b.dims(240), "epfd": _epfd(b.u(270, 4)), "eta": eta, "draught": None if dr is None else dr / 10,
            "destination": b.text(302, 120)}


def _aircraft(b: _Bits) -> dict:
    alt = b.u(38, 12, 4095)                                            # 4094: that or more
    return {"altitude": alt, "speed": b.u(50, 10, 1023), "accuracy": b.flag(60), **b.pos(61), "course": b.course(116),
            "second": _second(b.u(128, 6))}


def _position_b(b: _Bits) -> dict:
    return {"speed": b.speed(46), "accuracy": b.flag(56), **b.pos(57), "course": b.course(112), "heading": b.heading(124),
            "second": _second(b.u(133, 6))}


def _extended_b(b: _Bits) -> dict:
    t = b.u(263, 8)
    return {**_position_b(b), "name": b.text(143, 120), "ship_type": t, "ship_type_text": ship_type(t), **b.dims(271),
            "epfd": _epfd(b.u(301, 4))}


def _aid(b: _Bits) -> dict:
    t = b.u(38, 5)
    name = (b.text(43, 120) or "") + ((b.text(272, (len(b.b) - 272) // 6 * 6) or "") if len(b.b) >= 278 else "")
    return {"aid_type": t, "aid_type_text": AID_TYPES[t], "name": name or None, "accuracy": b.flag(163), **b.pos(164), **b.dims(219),
            "epfd": _epfd(b.u(249, 4)), "second": _second(b.u(253, 6)), "off_position": b.flag(259), "virtual": b.flag(269)}


def _static_b(b: _Bits) -> dict | None:
    part = b.u(38, 2)
    if part == 0:
        return {"part": "A", "name": b.text(40, 120)}
    if part != 1:
        return None
    t = b.u(40, 8)
    out = {"part": "B", "ship_type": t, "ship_type_text": ship_type(t), "vendor": b.text(48, 18), "callsign": b.text(90, 42)}
    if kind(b.u(8, 30)) == "craft":                                    # auxiliary craft: the MMSI of the mother ship instead
        return {**out, "mothership": b.u(132, 30, 0)}
    return {**out, **b.dims(132)}


def _long_range(b: _Bits) -> dict:
    st, sp, co = b.u(40, 4), b.u(79, 6, 63), b.u(85, 9)
    return {"accuracy": b.flag(38), "raim": b.flag(39), "status": st, "status_text": NAV_STATUS[st], **b.pos(44, 18, 600.0),
            "speed": sp, "course": co if co is not None and co < 360 else None, "coarse": True}


_PARSERS = {1: _position_a, 2: _position_a, 3: _position_a, 4: _base, 5: _static, 9: _aircraft, 11: _base,
            14: lambda b: {"text": b.text(40, 966)}, 18: _position_b, 19: _extended_b, 21: _aid, 24: _static_b, 27: _long_range}


def parse(bits: str) -> dict | None:
    if len(bits) < 38:
        return None
    b = _Bits(bits)
    t, mmsi = b.u(0, 6), b.u(8, 30)
    lim = _LENGTHS.get(t)
    if lim is None or not lim[0] <= len(bits) <= lim[1] or mmsi > 999999999:
        return None
    out = {"type": t, "mmsi": mmsi, "repeat": b.u(6, 2), "kind": kind(mmsi), "country": country(mmsi)}
    if t in _PARSERS:
        f = _PARSERS[t](b)
        if f is None:
            return None
        out.update(f)
    if t in (18, 19):
        out["class"] = "B"
    return out
