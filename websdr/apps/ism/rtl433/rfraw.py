"""Read and write pulse trains in rtl_433's text formats: RfRaw (``AA B0 ...`` / ``AA B1 ...`` hex strings of Portisch
firmware / Sonoff RF bridges) and ``.ook`` pulse files (one ``<pulse_us> <gap_us>`` line per pulse with ``;`` headers).

Ported from rtl_433 src/rfraw.c and src/pulse_data.c (``pulse_data_load`` / ``pulse_data_dump``) (GPL-2.0-or-later),
Copyright (C) 2020 Christian W. Zuckschwerdt <zany@triq.net>, (C) 2015 Tommy Vestermark.

    pd = rfraw_parse("AA B1 04 0100 0200 0300 0400 12121234 55")        # PulseData at 1 MS/s
    packages = load_ook(open("capture.ook").read())                      # list of PulseData
    text = dump_ook(pd)
    print(rfraw_emit(pd))                                                # AA B1 ... 55
"""
from __future__ import annotations

from typing import Optional

from .constants import PD_MAX_PULSES
from .pulse_data import PulseData

__all__ = ["rfraw_check", "rfraw_parse", "rfraw_emit", "load_ook", "dump_ook"]


class _Cursor:
    def __init__(self, s: str, pos: int = 0) -> None:
        self.s = s
        self.pos = pos

    def nibble(self) -> int:
        s = self.s
        if self.pos >= len(s):
            return -1
        while self.pos < len(s) and s[self.pos] in " \t-:":
            self.pos += 1
        if self.pos >= len(s):
            return -1
        c = s[self.pos]
        if c in "0123456789abcdefABCDEF":
            self.pos += 1
            return int(c, 16)
        return -1

    def byte(self) -> int:
        h = self.nibble()
        l = self.nibble()
        return (h << 4) | l if h >= 0 and l >= 0 else -1

    def word(self) -> int:
        h = self.byte()
        l = self.byte()
        return (h << 8) | l if h >= 0 and l >= 0 else -1

    def peek_byte(self) -> int:
        save = self.pos
        b = self.byte()
        self.pos = save
        return b

    def at_end(self) -> bool:
        return self.pos >= len(self.s)


def rfraw_check(s: str) -> bool:
    """True if the string starts with ``AA B0`` or ``AA B1``."""
    c = _Cursor(s)
    return c.nibble() == 0xA and c.nibble() == 0xA and c.nibble() == 0xB and (c.nibble() | 1) == 0x1


def _parse_one(data: PulseData, c: _Cursor) -> bool:
    if c.at_end():
        return False
    if c.byte() != 0xAA:
        return False
    fmt = c.byte()
    if fmt not in (0xB0, 0xB1):
        return False
    if fmt == 0xB0:
        c.byte()  # ignore len
    bins_len = c.byte()
    if bins_len > 8:
        return False
    repeats = 1
    if fmt == 0xB0:
        repeats = c.byte()
    bins = [0] * 8
    for i in range(bins_len):
        bins[i] = c.word()

    # check if this is the old or new format
    oldfmt = True
    t = _Cursor(c.s, c.pos)
    while not t.at_end():
        b = t.byte()
        if b < 0 or b == 0x55:
            break
        if b & 0x88:
            oldfmt = False
            break

    prev_pulses = data.num_pulses
    pulse_needed = True
    aligned = True
    pulses, gaps = data.pulse, data.gap
    # read all as long as the pulse data array has enough space
    cur_pulse = 0
    while not c.at_end() and len(gaps) < PD_MAX_PULSES - 1:
        if aligned and c.peek_byte() == 0x55:
            c.byte()  # consume 0x55
            break
        w = c.nibble()
        aligned = not aligned
        if w < 0:
            return False
        if w >= 8 or (oldfmt and not aligned):  # pulse
            if not pulse_needed:
                pulses.append(cur_pulse)
                gaps.append(0)
            cur_pulse = bins[w & 7]
            pulse_needed = False
        else:  # gap
            if pulse_needed:
                cur_pulse = 0
            pulses.append(cur_pulse)
            gaps.append(bins[w])
            pulse_needed = True

    # expand repeats as long as the pulse data array has enough space
    pkt = len(pulses) - prev_pulses
    for _ in range(1, repeats):
        if len(pulses) + pkt > PD_MAX_PULSES:
            break
        pulses.extend(pulses[prev_pulses:prev_pulses + pkt])
        gaps.extend(gaps[prev_pulses:prev_pulses + pkt])
    data.sample_rate = 1000000  # us
    return True


def rfraw_parse(text: str, data: Optional[PulseData] = None) -> PulseData:
    """Parse one or more RfRaw packets (separated by whitespace, ``+`` or ``-``) into a pulse train in
    microseconds (``sample_rate`` 1 MS/s). ``data`` is extended if given."""
    data = data if data is not None else PulseData(sample_rate=1000000)
    c = _Cursor(text)
    while not c.at_end():
        while not c.at_end() and c.s[c.pos] in " \t\r\n+-":  # skip whitespace and separators
            c.pos += 1
        if not _parse_one(data, c):
            break
    data.sample_rate = 1000000
    return data


def rfraw_emit(pd: PulseData, max_bins: int = 8, tolerance: float = 0.15) -> str:
    """Write a pulse train as an RfRaw ``AA B1`` string: widths (us) are clustered into at most ``max_bins`` bins
    (greedy, +-``tolerance`` relative), two nibbles per mark / space (``8|bin`` for a mark)."""
    k = 1e6 / pd.sample_rate
    widths = sorted({round(w * k) for w in list(pd.pulse) + list(pd.gap) if w > 0})
    bins: list[list[int]] = []
    for w in widths:
        if bins and w <= bins[-1][0] * (1 + tolerance):
            bins[-1].append(w)
        else:
            bins.append([w])
    while len(bins) > max_bins:  # merge the two closest bins
        i = min(range(len(bins) - 1), key=lambda j: bins[j + 1][0] / bins[j][0])
        bins[i] += bins.pop(i + 1)
    centers = [round(sum(b) / len(b)) for b in bins]

    def nearest(w: float) -> int:
        w = w * k
        return min(range(len(centers)), key=lambda j: abs(centers[j] - w))

    out = ["AA", "B1", "%02X" % len(centers)] + ["%04X" % c for c in centers]
    nib = []
    for p, g in zip(pd.pulse, pd.gap):
        nib.append("%X" % (8 | nearest(p)))
        nib.append("%X" % nearest(g))
    s = "".join(nib)
    if len(s) % 2:
        s += "0"
    return " ".join(out) + " " + s + " 55"


# ---------------------------------------------------------------------------------------------------- .ook files
def load_ook(text: str, sample_rate: int = 250000) -> list[PulseData]:
    """Parse the contents of an ``.ook`` pulse file: ``;`` header lines, then ``<pulse_us> <gap_us>`` lines per package,
    packages separated by the next header. Times are converted to samples at ``sample_rate``."""
    packages: list[PulseData] = []
    to_sample = sample_rate / 1e6
    cur: Optional[PulseData] = None
    hdr = {}
    for line in text.splitlines():
        if line.startswith(";"):
            if cur is not None and cur.num_pulses:
                packages.append(cur)
                cur = None
                hdr = {}
            key, _, rest = line[1:].partition(" ")
            if key in ("freq1", "freq2", "centerfreq"):
                try:
                    hdr[key] = float(rest.split()[0])
                except (ValueError, IndexError):
                    pass
            continue
        if cur is None:
            cur = PulseData(sample_rate=sample_rate)
            cur.freq1_hz = hdr.get("freq1", 0.0)
            cur.freq2_hz = hdr.get("freq2", 0.0)
            cur.centerfreq_hz = hdr.get("centerfreq", 0.0)
            if cur.freq2_hz:
                cur.fsk_f2_est = 1
        if rfraw_check(line):
            tmp = rfraw_parse(line)
            for p, g in zip(tmp.pulse, tmp.gap):
                cur.pulse.append(int(to_sample * p))
                cur.gap.append(int(to_sample * g))
            continue
        parts = line.replace(",", " ").split()
        if len(parts) < 2:
            continue
        try:
            mark, space = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        if mark < 0 or space < 0 or mark > 100000 or space > 100000:
            continue
        cur.pulse.append(int(to_sample * mark))
        cur.gap.append(int(to_sample * space))
    if cur is not None and cur.num_pulses:
        packages.append(cur)
    return packages


def dump_ook(pd: PulseData) -> str:
    """``pulse_data_dump``: the ``.ook`` text of one package (``;`` headers and ``<pulse_us> <gap_us>`` lines)."""
    lines = []
    if pd.fsk_f2_est:
        lines += [";fsk %u pulses" % pd.num_pulses, ";freq1 %.0f" % pd.freq1_hz, ";freq2 %.0f" % pd.freq2_hz]
    else:
        lines += [";ook %u pulses" % pd.num_pulses, ";freq1 %.0f" % pd.freq1_hz]
    lines += [";centerfreq %.0f Hz" % pd.centerfreq_hz, ";samplerate %u Hz" % pd.sample_rate,
              ";sampledepth %u bits" % pd.depth_bits, ";range %.1f dB" % pd.range_db, ";rssi %.1f dB" % pd.rssi_db,
              ";snr %.1f dB" % pd.snr_db, ";noise %.1f dB" % pd.noise_db]
    k = 1e6 / pd.sample_rate
    lines += ["%.0f %.0f" % (p * k, g * k) for p, g in zip(pd.pulse, pd.gap)]
    lines.append(";end")
    return "\n".join(lines) + "\n"
