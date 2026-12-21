"""Command line interface:  tetra-sdr live | scan | file"""
from __future__ import annotations

import argparse
import json
import math
import signal as _signal
import sys
import time
from fractions import Fraction

import numpy as np
from scipy import signal

from . import phy, sources
from .decoder import Decoder, Event

COLORS = {"sync": "\033[1;32m", "sysinfo": "\033[36m", "call": "\033[1;33m", "sds": "\033[1;35m",
          "traffic": "\033[2m", "mac": "\033[0m", "info": "\033[0m"}
RESET = "\033[0m"


def parse_freq(s: str) -> float:
    s = s.strip().lower()
    mult = 1.0
    if s.endswith("k"):
        mult, s = 1e3, s[:-1]
    elif s.endswith("m"):
        mult, s = 1e6, s[:-1]
    elif s.endswith("g"):
        mult, s = 1e9, s[:-1]
    v = float(s) * mult
    return v * 1e6 if v < 6e3 else v  # a bare 392.1 means MHz


class Printer:
    def __init__(self, log=None, jsonl=None, color=True, quiet_traffic=False):
        self.log, self.jsonl = log, jsonl
        self.color = color and sys.stdout.isatty()
        self.quiet_traffic = quiet_traffic
        self._last_traffic = 0.0
        self._last: dict = {}

    def __call__(self, e: Event):
        if e.kind == "traffic":
            if self.quiet_traffic or time.time() - self._last_traffic < 2.0:
                return
            self._last_traffic = time.time()
        # collapse the same message repeated every frame
        key = (e.kind, e.text)
        if e.kind in ("sysinfo", "sync") and self._last.get(e.kind) == key and time.time() - e.t < 30:
            if time.time() - self._last.get(e.kind + "_t", 0) < 30:
                return
        self._last[e.kind], self._last[e.kind + "_t"] = key, time.time()
        stamp = time.strftime("%H:%M:%S", time.localtime(e.t))
        line = f"{stamp}  {e.text}"
        c = COLORS.get(e.kind, "") if self.color else ""
        print(f"{c}{line}{RESET if c else ''}", flush=True)
        if self.log:
            self.log.write(line + "\n")
            self.log.flush()
        if self.jsonl:
            self.jsonl.write(json.dumps({"t": e.t, "kind": e.kind, "text": e.text,
                                         "data": {k: v for k, v in e.data.items()
                                                  if isinstance(v, (int, float, str, bool))}}) + "\n")
            self.jsonl.flush()


def run_stream(blocks, fs: float, offset_hz: float, dec: Decoder, seconds: float | None = None,
               status_every: float = 10.0, final=True):
    fe = phy.Frontend(fs, offset_hz)
    finder = phy.BurstFinder()
    t0 = last = time.time()
    n = 0
    for blk in blocks:
        n += len(blk)
        for b in finder.feed(fe.process(blk)):
            dec.process(b)
            finder.mode_hint = dec.mode
        now = time.time()
        if status_every and now - last > status_every:
            last = now
            s = dec.state
            tot = s.bursts_ok + s.bursts_bad
            dec.on_event(Event("info", f"[status] {'synced' if dec.synced else 'searching'}  bursts ok {s.bursts_ok}/{tot}"
                                       f"  traffic slots {s.traffic_slots}  freq error {s.freq_error_hz:+.0f} Hz"))
        if seconds and n / fs >= seconds:
            break
    if final:
        for b in finder.feed(np.zeros(0, dtype=np.complex64), final=True):
            dec.process(b)


def summary(dec: Decoder):
    s = dec.state
    print("\n--- summary ---")
    if not dec.synced:
        print("No TETRA synchronisation found. Check frequency, gain and antenna (see README, 'Troubleshooting').")
        return
    print(f"Mode: {s.mode}   MCC={s.mcc} MNC={s.mnc} CC={s.colour_code}  LA={s.location_area}")
    if s.dl_frequency:
        print(f"Main carrier: {s.dl_frequency / 1e6:.4f} MHz")
    if len(s.carriers) > 1:
        print("Carriers seen: " + ", ".join(f"{hz / 1e6:.4f}" for hz in sorted(s.carriers)) + " MHz")
    tot = s.bursts_ok + s.bursts_bad
    print(f"Bursts decoded OK: {s.bursts_ok}/{tot}   traffic slots: {s.traffic_slots}")
    if s.ssis:
        top = sorted(s.ssis.items(), key=lambda kv: -kv[1])[:15]
        print("Addresses heard (ISSI/GSSI: count): " + ", ".join(f"{k}:{v}" for k, v in top))


def cmd_live(a):
    freq = parse_freq(a.freq)
    src = sources.RtlSdrSource(freq, rate=int(a.rate), gain=a.gain, ppm=a.ppm, offset_hz=a.offset, device=a.device)
    return _run_with(a, src.blocks(), src.rate, src.offset_hz, f"Listening on {freq / 1e6:.4f} MHz "
                     f"(tuner at {src.center / 1e6:.4f} MHz, {a.rate / 1e6:.2f} MS/s). Ctrl-C to stop.", src.close)


def _make_voice(a, say):
    if not (getattr(a, "audio", False) or getattr(a, "save_audio", None)):
        return None
    from . import codec, voice
    if not codec.binaries():
        print("Voice needs the ETSI speech codec (downloaded once from etsi.org and built locally).")
        if sys.stdin.isatty() and input("Download and build it now? [y/N] ").strip().lower() not in ("y", "s", "si"):
            raise RuntimeError("voice disabled: run `tetra-sdr setup-codec` when you want it")
        codec.setup(print)
    return voice.VoiceSink(play=getattr(a, "audio", False), save_dir=getattr(a, "save_audio", None), on_message=say)


def cmd_web(a):
    try:
        from .web import server
    except ImportError as e:
        raise RuntimeError(f"the web interface needs aiohttp ({e}); run: pip install aiohttp")
    return server.main_web(a)


def cmd_setup_codec(a):
    from . import codec
    codec.setup(print, force=a.force)
    return 0


def _run_with(a, blocks, fs, offset, banner, closer=lambda: None):
    log = open(a.log, "a") if a.log else None
    jl = open(a.json, "a") if a.json else None
    printer = Printer(log, jl, color=not a.no_color, quiet_traffic=a.quiet)
    dec = Decoder(printer)
    dec.voice = _make_voice(a, lambda m: printer(Event("call", m)))
    print(banner, flush=True)
    stop = {"v": False}
    _signal.signal(_signal.SIGINT, lambda *_: stop.__setitem__("v", True))

    def gen():
        for b in blocks:
            if stop["v"]:
                return
            yield b

    try:
        run_stream(gen(), fs, offset, dec, seconds=a.seconds)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
    finally:
        closer()
        if dec.voice:
            dec.voice.finish()
    summary(dec)
    return 0 if dec.synced else 1


def cmd_file(a):
    x, fs = sources.read_file(a.path, int(a.rate) if a.rate else None, a.format)
    if a.offset:
        x = x * np.exp(-2j * np.pi * a.offset * np.arange(len(x)) / fs).astype(np.complex64)
    if fs % phy.FS_WORK:
        fr = Fraction(phy.FS_WORK, int(fs)).limit_denominator(100000)
        x = signal.resample_poly(x, fr.numerator, fr.denominator).astype(np.complex64)
        fs = phy.FS_WORK
    n = 262_144 - 262_144 % int(fs // phy.FS_WORK)
    blocks = (x[i:i + n] for i in range(0, len(x), n))
    a.seconds = None
    return _run_with(a, blocks, fs, 0.0, f"Decoding {a.path} ({len(x) / fs:.1f} s at {fs / 1e3:.0f} kS/s)")


# ------------------------------------------------------------------------------------------- scan

def find_channels(iq: np.ndarray, fs: float, center: float, min_snr_db: float = 10.0,
                  bw: float = 20_000.0) -> list[tuple[float, float]]:
    """Return [(frequency_hz, snr_db)] of narrowband signals in an IQ capture."""
    nfft = 1 << 14
    f, p = signal.welch(iq, fs=fs, nperseg=nfft, return_onesided=False, detrend=False)
    order = np.argsort(f)
    f, p = f[order], p[order]
    df = f[1] - f[0]
    w = max(1, int(bw / df))
    chan = np.convolve(p, np.ones(w) / w, mode="same")  # mean power in a channel-wide window
    usable = np.abs(f) < 0.42 * fs
    # skip the DC spike of the tuner
    usable &= np.abs(f) > 15_000
    floor = np.median(chan[usable])
    snr = 10 * np.log10(np.maximum(chan, 1e-30) / floor)
    out: list[tuple[float, float]] = []
    for i in np.argsort(-snr):
        if not usable[i] or snr[i] < min_snr_db:
            break
        if all(abs(f[i] - g) > 25_000 for g, _ in [(x - center, 0) for x, _ in out]):
            out.append((center + f[i], float(snr[i])))
    return out


def cmd_scan(a):
    lo, hi = parse_freq(a.start), parse_freq(a.end)
    rate = 2_400_000
    step = 2_000_000
    found: list[tuple[float, float]] = []
    c = lo + step / 2
    print(f"Scanning {lo / 1e6:.3f}-{hi / 1e6:.3f} MHz for narrowband signals...", flush=True)
    while c - step / 2 < hi:
        src = sources.RtlSdrSource(c, rate=rate, gain=a.gain, ppm=a.ppm, offset_hz=0, device=a.device)
        try:
            src.capture(0.3)  # settle
            iq = src.capture(a.dwell)
        finally:
            src.close()
        for fr, snr in find_channels(iq, rate, c, a.min_snr):
            if lo <= fr <= hi:
                found.append((fr, snr))
                print(f"  signal at {fr / 1e6:9.4f} MHz   SNR {snr:4.1f} dB", flush=True)
        c += step
    if not found:
        print("No signals found. Raise the gain (-g 40) or lower --min-snr.")
        return 1
    if not a.decode:
        print("\nRun again with --decode to try to decode each of them, or use: tetra-sdr live -f <MHz>")
        return 0
    print("\nTrying to decode each signal...")
    best = None
    for fr, snr in sorted(found, key=lambda t: -t[1])[: a.top]:
        dec = Decoder(lambda e: None)
        src = sources.RtlSdrSource(fr, rate=1_800_000, gain=a.gain, ppm=a.ppm, offset_hz=sources.DEFAULT_OFFSET,
                                   device=a.device)
        try:
            run_stream(src.blocks(), src.rate, src.offset_hz, dec, seconds=a.listen, status_every=0)
        except RuntimeError:
            pass
        finally:
            src.close()
        s = dec.state
        ok = f"TETRA {s.mode}  MCC={s.mcc} MNC={s.mnc} CC={s.colour_code}" if dec.synced else "no TETRA sync"
        print(f"  {fr / 1e6:9.4f} MHz -> {ok}")
        if dec.synced and best is None:
            best = fr
    if best:
        print(f"\nDecode live with:  tetra-sdr live -f {best / 1e6:.4f}")
    return 0 if best else 1


def carrier_report(carriers: dict, usable_span: float = 1_600_000.0) -> str:
    """Table of the carriers a network was seen using, and whether one dongle can cover them."""
    if not carriers:
        return "No carriers seen yet (needs a SYSINFO and, for traffic carriers, some call set-ups)."
    main = next((hz for hz, c in carriers.items() if c["role"] == "main"), min(carriers))
    lines = ["  carrier (MHz)   offset from main   role      slots   seen"]
    for hz in sorted(carriers):
        c = carriers[hz]
        slots = ",".join(f"TS{t}" for t in sorted(c["slots"])) or "-"
        lines.append(f"  {hz / 1e6:11.4f}   {(hz - main) / 1e3:+10.0f} kHz   {c['role']:8s}  {slots:6s}  {c['count']}x")
    lo, hi = min(carriers), max(carriers)
    span = hi - lo
    if span <= usable_span:
        lines.append(f"\nSpan {span / 1e6:.3f} MHz: fits in one RTL-SDR (about {usable_span / 1e6:.1f} MHz usable). "
                     f"Tuner centre: {(lo + hi) / 2e6:.4f} MHz.")
    else:
        lines.append(f"\nSpan {span / 1e6:.3f} MHz: too wide for one dongle (about {usable_span / 1e6:.1f} MHz usable). "
                     "Use two dongles or follow a subset of the carriers.")
    return "\n".join(lines)


def cmd_carriers(a):
    """Listen to the control channel for a while and list every carrier the network assigns calls to."""
    dec = Decoder(lambda e: print(f"{time.strftime('%H:%M:%S')}  {e.text}", flush=True)
                  if e.kind in ("carrier", "info") else None)
    if a.file:
        x, fs = sources.read_file(a.file, int(a.rate) if a.rate else None, a.format)
        if a.offset:
            x = x * np.exp(-2j * np.pi * a.offset * np.arange(len(x)) / fs).astype(np.complex64)
        if fs % phy.FS_WORK:
            fr = Fraction(phy.FS_WORK, int(fs)).limit_denominator(100000)
            x = signal.resample_poly(x, fr.numerator, fr.denominator).astype(np.complex64)
            fs = phy.FS_WORK
        n = 262_144 - 262_144 % int(fs // phy.FS_WORK)
        blocks, offset, secs, closer = (x[i:i + n] for i in range(0, len(x), n)), 0.0, None, (lambda: None)
        print(f"Reading carriers from {a.file} ...")
    else:
        src = sources.RtlSdrSource(parse_freq(a.freq), rate=sources.DEFAULT_RATE, gain=a.gain, ppm=a.ppm,
                                   offset_hz=sources.DEFAULT_OFFSET, device=a.device)
        blocks, fs, offset, secs, closer = src.blocks(), src.rate, src.offset_hz, a.minutes * 60, src.close
        print(f"Listening on {parse_freq(a.freq) / 1e6:.4f} MHz for {a.minutes:g} min; carriers are listed as "
              f"they appear. Ctrl-C to stop early.", flush=True)
    stop = {"v": False}
    _signal.signal(_signal.SIGINT, lambda *_: stop.__setitem__("v", True))
    try:
        run_stream((b for b in blocks if not stop["v"]), fs, offset, dec, seconds=secs, status_every=60)
    except RuntimeError as e:
        print(f"error: {e}", file=sys.stderr)
    finally:
        closer()
    print("\n--- carriers used by this network ---")
    print(carrier_report(dec.state.carriers))
    return 0 if dec.state.carriers else 1


def cmd_selftest(a):
    """Decode a synthetic TMO + DMO signal: proves the install and the whole decoding chain work."""
    from . import synth
    ok = True
    for name, iq, expect in (("TMO downlink", synth.make_downlink(seconds=3.0), ("TMO", 214, 9)),
                             ("DMO sync bursts", synth.make_dmo_sync(), ("DMO", None, None))):
        events: list[Event] = []
        dec = Decoder(events.append)
        n = 262_144 - 262_144 % 25
        run_stream([iq[i:i + n] for i in range(0, len(iq), n)], 1_800_000, 250_000, dec, status_every=0)
        s = dec.state
        good = dec.synced and s.mode == expect[0] and (expect[1] is None or (s.mcc, s.mnc) == expect[1:])
        if name.startswith("TMO"):
            good = good and any(e.kind == "sds" and "HELLO WALKIE" in e.text for e in events)
        print(f"{'PASS' if good else 'FAIL'}  {name}: {s.bursts_ok} bursts decoded, {len(events)} events")
        ok &= good
    return 0 if ok else 1


def build_parser():
    p = argparse.ArgumentParser(prog="tetra-sdr", description="TETRA decoder for RTL-SDR (TMO and DMO).")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--log", help="append decoded lines to this text file")
        sp.add_argument("--json", help="append decoded events to this JSON-lines file")
        sp.add_argument("--no-color", action="store_true")
        sp.add_argument("--quiet", action="store_true", help="do not print traffic-slot notices")
        sp.add_argument("--audio", action="store_true", help="decode voice calls and play them")
        sp.add_argument("--save-audio", metavar="DIR", help="decode voice calls and save each one as a WAV file")

    live = sub.add_parser("live", help="decode a frequency from an RTL-SDR")
    live.add_argument("-f", "--freq", required=True, help="channel frequency, e.g. 392.1 or 392.1M")
    live.add_argument("-g", "--gain", type=float, default=None, help="tuner gain in dB (default: automatic)")
    live.add_argument("-p", "--ppm", type=int, default=0, help="frequency correction in ppm")
    live.add_argument("-d", "--device", type=int, default=0)
    live.add_argument("--rate", type=float, default=sources.DEFAULT_RATE, help="sample rate (multiple of 72000)")
    live.add_argument("--offset", type=float, default=sources.DEFAULT_OFFSET,
                      help="tune this many Hz below the channel to avoid the DC spike (default 250000)")
    live.add_argument("--seconds", type=float, default=None, help="stop after this long")
    common(live)
    live.set_defaults(fn=cmd_live)

    sc = sub.add_parser("scan", help="find TETRA channels in a band")
    sc.add_argument("start")
    sc.add_argument("end")
    sc.add_argument("-g", "--gain", type=float, default=None)
    sc.add_argument("-p", "--ppm", type=int, default=0)
    sc.add_argument("-d", "--device", type=int, default=0)
    sc.add_argument("--dwell", type=float, default=0.5, help="seconds captured per 2 MHz window")
    sc.add_argument("--min-snr", type=float, default=10.0)
    sc.add_argument("--decode", action="store_true", help="try to decode every signal found")
    sc.add_argument("--top", type=int, default=8, help="how many signals to try with --decode")
    sc.add_argument("--listen", type=float, default=4.0, help="seconds per signal with --decode")
    sc.set_defaults(fn=cmd_scan)

    wb = sub.add_parser("web", help="web interface: live channels, buffered audio, rewind, remote listening")
    wb.add_argument("-f", "--freq", help="channel frequency (MHz) for the RTL-SDR")
    wb.add_argument("--file", help="replay an IQ recording (in real time) instead of using the radio")
    wb.add_argument("--demo", action="store_true", help="fake calls, no radio or codec needed")
    wb.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1; 0.0.0.0 needs --token)")
    wb.add_argument("--port", type=int, default=8080)
    wb.add_argument("--token", help="access token required by every request (generated if --host is not loopback)")
    wb.add_argument("--retention-min", type=float, default=30.0, help="minutes of audio kept per channel")
    wb.add_argument("--speed", type=float, default=1.0, help="replay speed for --file / --demo")
    wb.add_argument("--rate", type=float, default=None, help="sample rate (raw recordings / RTL)")
    wb.add_argument("--format", choices=["cu8", "cs8", "cs16", "cf32", "wav"], default=None)
    wb.add_argument("--offset", type=float, default=None, help="Hz between recording/tuner centre and channel")
    wb.add_argument("-g", "--gain", type=float, default=None)
    wb.add_argument("-p", "--ppm", type=int, default=0)
    wb.add_argument("-d", "--device", type=int, default=0)
    wb.set_defaults(fn=cmd_web)

    ca = sub.add_parser("carriers", help="list the carriers the network uses (to plan multi-carrier listening)")
    ca.add_argument("-f", "--freq", help="control channel frequency (MHz)")
    ca.add_argument("--file", help="read an IQ recording instead of the radio")
    ca.add_argument("--rate", type=float, default=None)
    ca.add_argument("--format", choices=["cu8", "cs8", "cs16", "cf32", "wav"], default=None)
    ca.add_argument("--offset", type=float, default=0.0)
    ca.add_argument("--minutes", type=float, default=5.0, help="how long to listen (default 5)")
    ca.add_argument("-g", "--gain", type=float, default=None)
    ca.add_argument("-p", "--ppm", type=int, default=0)
    ca.add_argument("-d", "--device", type=int, default=0)
    ca.set_defaults(fn=cmd_carriers)

    sc2 = sub.add_parser("setup-codec", help="download and build the ETSI speech codec (needed for --audio)")
    sc2.add_argument("--force", action="store_true")
    sc2.set_defaults(fn=cmd_setup_codec)

    st = sub.add_parser("selftest", help="decode a built-in synthetic signal to verify the installation")
    st.set_defaults(fn=cmd_selftest)

    fl = sub.add_parser("file", help="decode an IQ recording")
    fl.add_argument("path")
    fl.add_argument("--rate", type=float, default=None, help="sample rate (needed for raw files)")
    fl.add_argument("--format", choices=["cu8", "cs8", "cs16", "cf32", "wav"], default=None)
    fl.add_argument("--offset", type=float, default=0.0,
                    help="Hz between the recording centre and the TETRA channel (signal above centre = positive)")
    common(fl)
    fl.set_defaults(fn=cmd_file)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except (RuntimeError, ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
