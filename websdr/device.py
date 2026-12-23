"""SDR hardware abstraction: rtl_tcp client, synthetic demo device and the ownership manager."""
from __future__ import annotations

import asyncio
import collections
import math
import shutil
import re
import socket
import struct
import subprocess
import threading
import time

import numpy as np

from .dsp import iq_from_u8


class DeviceError(RuntimeError):
    pass


class TuningRefused(DeviceError):
    """The radio is fine, but another app that shares it would lose its signal: everything stays as it was."""


class SdrDevice:
    """Abstract IQ source. `read` blocks and returns exactly n complex64 samples (|x| <= ~1)."""

    kind = "abstract"
    name = "SDR device"

    def __init__(self) -> None:
        self.sample_rate = 2_400_000
        self.center_hz = 100e6
        self.gain: float | None = None
        self.ppm = 0
        self.bias: bool | None = None          # power for an LNA through the antenna cable; None = leave it as it is

    def open(self, center_hz: float, sample_rate: int, gain: float | None = None, ppm: int = 0) -> None:
        raise NotImplementedError

    def read(self, n: int) -> np.ndarray:
        raise NotImplementedError

    def retune(self, center_hz: float) -> None:
        raise NotImplementedError

    def set_gain(self, gain: float | None) -> None:
        raise NotImplementedError

    def set_ppm(self, ppm: int) -> None:
        raise NotImplementedError

    def set_bias(self, on: bool) -> None:
        raise DeviceError("the bias tee of this radio cannot be switched from here")

    def set_sample_rate(self, rate: int) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass

    @staticmethod
    def available() -> bool:
        return True


# ----------------------------------------------------------------------------------------------- rtl_tcp

CMD_FREQ, CMD_RATE, CMD_GAIN_MODE, CMD_GAIN, CMD_PPM, CMD_AGC, CMD_BIAS = 0x01, 0x02, 0x03, 0x04, 0x05, 0x08, 0x0E


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RtlTcpDevice(SdrDevice):
    """RTL-SDR through a private `rtl_tcp` child process (loopback only)."""

    kind = "rtl"
    # After a retune, up to one USB transfer (librtlsdr default 262144 bytes = 131072 samples) still holds data
    # acquired at the old frequency (partly, the transfer straddles the retune), so scanners must skip that much.
    retune_latency_samples = 131072

    def __init__(self, device_index: int = 0, host: str | None = None, port: int | None = None,
                 binary: str = "rtl_tcp", connect_timeout: float = 6.0) -> None:
        super().__init__()
        self.device_index = device_index
        self._external = (host, port) if host and port else None      # connect to an existing server (tests)
        self.binary = binary
        self.connect_timeout = connect_timeout
        self.name = f"RTL-SDR #{device_index} (rtl_tcp)"
        self.tuner = ""
        self._proc: subprocess.Popen | None = None
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()

    @staticmethod
    def available() -> bool:
        return shutil.which("rtl_tcp") is not None

    # ---- lifecycle
    def open(self, center_hz, sample_rate, gain=None, ppm=0) -> None:
        if self._sock:
            return
        if self._external:
            host, port = self._external
        else:
            exe = shutil.which(self.binary)
            if not exe:
                raise DeviceError("rtl_tcp not found (install the rtl-sdr package)")
            host, port = "127.0.0.1", _free_port()
            # rtl_tcp sets the bias tee when it starts: on with -T, off without it
            self._proc = subprocess.Popen([exe, "-a", host, "-p", str(port), "-d", str(self.device_index)] + (["-T"] if self.bias else []),
                                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            self._sock = self._connect(host, port)
            hdr = self._recv_exact(12)
        except Exception:
            self.close()
            raise
        if hdr[:4] != b"RTL0":
            self.close()
            raise DeviceError("not an rtl_tcp server (bad header)")
        tuner_type, gain_count = struct.unpack(">II", hdr[4:12])
        self.tuner = {1: "E4000", 2: "FC0012", 3: "FC0013", 4: "FC2580", 5: "R820T", 6: "R828D"}.get(tuner_type, "?")
        self.sample_rate, self.center_hz, self.gain, self.ppm = int(sample_rate), float(center_hz), gain, int(ppm)
        self._send(CMD_RATE, int(sample_rate))
        self._send(CMD_PPM, int(ppm), signed=True)
        self._apply_gain()
        if self._external and self.bias is not None:
            self._send(CMD_BIAS, int(self.bias))
        self._send(CMD_FREQ, int(round(center_hz)))

    def _connect(self, host: str, port: int) -> socket.socket:
        end = time.monotonic() + self.connect_timeout
        while True:
            if self._proc and self._proc.poll() is not None:
                err = (self._proc.stderr.read() or b"").decode(errors="replace").strip() if self._proc.stderr else ""
                raise DeviceError("rtl_tcp exited: " + (err.splitlines()[-1] if err else f"code {self._proc.returncode}")
                                  + " (is the dongle in use by another program?)")
            try:
                s = socket.create_connection((host, port), timeout=1.0)
                s.settimeout(5.0)
                return s
            except OSError:
                if time.monotonic() > end:
                    raise DeviceError("could not connect to rtl_tcp") from None
                time.sleep(0.1)

    def _recv_exact(self, n: int) -> bytes:
        buf = bytearray(n)
        view, got = memoryview(buf), 0
        s = self._sock
        if s is None:
            raise DeviceError("device is closed")
        while got < n:
            try:
                k = s.recv_into(view[got:])
            except OSError as e:
                raise DeviceError(f"rtl_tcp read failed: {e}") from None
            if not k:
                raise DeviceError("rtl_tcp closed the connection")
            got += k
        return bytes(buf) if n < 64 else buf

    def _send(self, cmd: int, value: int, signed: bool = False) -> None:
        if not self._sock:
            raise DeviceError("device is closed")
        with self._lock:
            try:
                self._sock.sendall(struct.pack(">Bi" if signed else ">BI", cmd, value))
            except OSError as e:
                raise DeviceError(f"rtl_tcp write failed: {e}") from None

    def _apply_gain(self) -> None:
        if self.gain is None:
            self._send(CMD_GAIN_MODE, 0)
            self._send(CMD_AGC, 1)
        else:
            self._send(CMD_GAIN_MODE, 1)
            self._send(CMD_AGC, 0)
            self._send(CMD_GAIN, int(round(self.gain * 10)))

    # ---- data
    def read(self, n: int) -> np.ndarray:
        return iq_from_u8(self._recv_exact(2 * n))

    # ---- controls
    def retune(self, center_hz: float) -> None:
        self.center_hz = float(center_hz)
        self._send(CMD_FREQ, int(round(center_hz)))

    def set_gain(self, gain: float | None) -> None:
        self.gain = gain
        self._apply_gain()

    def set_ppm(self, ppm: int) -> None:
        self.ppm = int(ppm)
        self._send(CMD_PPM, self.ppm, signed=True)

    def set_bias(self, on: bool) -> None:
        self._send(CMD_BIAS, int(bool(on)))
        self.bias = bool(on)

    def set_sample_rate(self, rate: int) -> None:
        self.sample_rate = int(rate)
        self._send(CMD_RATE, self.sample_rate)

    def close(self) -> None:
        s, self._sock = self._sock, None
        if s:
            try:
                s.close()
            except OSError:
                pass
        p, self._proc = self._proc, None
        if p:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
            if p.stderr:
                p.stderr.close()


# ----------------------------------------------------------------------------------------------- synthetic

# (frequency Hz, kind, relative amplitude, program)
STATIONS = [
    (88.5e6, "wfm", 0.20, "music"), (91.3e6, "wfm", 0.12, "speech"), (94.0e6, "wfm", 0.25, "music"),
    (97.7e6, "wfm", 0.08, "speech"), (100.1e6, "wfm", 0.22, "music"), (101.6e6, "wfm", 0.15, "music"),
    (104.2e6, "wfm", 0.10, "speech"), (107.0e6, "wfm", 0.18, "music"),
    (145.5e6, "nfm", 0.20, "speech"), (118.0e6, "am", 0.20, "speech"),
]
AUDIO_RATE = 48000
_SCALES = [0, 2, 4, 7, 9, 12, 14, 16]       # pentatonic-ish steps


def _hash01(k: np.ndarray, seed: int) -> np.ndarray:
    x = (k.astype(np.int64) * 2654435761 + seed * 40503) & 0xFFFFFFFF
    x ^= x >> 15
    x = (x * 2246822519) & 0xFFFFFFFF
    x ^= x >> 13
    return (x & 0xFFFF) / 65535.0


def program_audio(k: np.ndarray, kind: str, seed: int) -> np.ndarray:
    """Deterministic audio (float, |x|<=~0.9) as a function of the 48 kHz sample index k."""
    t = k / AUDIO_RATE
    if kind == "music":
        note = np.floor(t / 0.35).astype(np.int64)
        root = 220.0 * 2 ** (np.array(_SCALES)[(_hash01(note, seed) * len(_SCALES)).astype(int)] / 12.0)
        env = 0.6 + 0.4 * np.exp(-((t % 0.35) * 6))
        a = np.sin(2 * np.pi * root * t) + 0.6 * np.sin(2 * np.pi * root * 1.5 * t) + 0.4 * np.sin(2 * np.pi * root * 2 * t)
        return 0.45 * env * a / 2.0
    # syllabic "speech": buzz at ~120 Hz with formant-ish partials, amplitude gated at ~4 syllables/s
    syl = np.floor(t / 0.22).astype(np.int64)
    gate = np.clip(np.sin(np.pi * (t % 0.22) / 0.22), 0, 1) * (_hash01(syl, seed) > 0.18)
    f0 = 110.0 + 40.0 * _hash01(syl // 5, seed + 1)
    fm1 = 500 + 600 * _hash01(syl, seed + 2)
    ph = 2 * np.pi * f0 * t
    a = np.sin(ph) + 0.7 * np.sin(2 * ph) + 0.8 * np.sin(2 * np.pi * np.round(fm1 / f0) * f0 * t) + 0.3 * np.sin(3 * ph)
    return 0.5 * gate * a / 2.0


class SyntheticDevice(SdrDevice):
    """Demo device: paced like real hardware, with FM/NFM/AM stations at fixed frequencies and a noise floor."""

    kind = "synthetic"
    name = "Demo device"
    retune_latency_samples = 0          # set to e.g. 131072 to mimic rtl_tcp's in-flight data after a retune

    def __init__(self, realtime: bool = True, lo_drift_hz: float = 5000.0, drift_period_s: float = 300.0,
                 noise: float = 0.01, seed: int = 1, stations=None) -> None:
        super().__init__()
        self.realtime, self.lo_drift_hz, self.drift_period_s, self.noise = realtime, lo_drift_hz, drift_period_s, noise
        self.stations = list(stations if stations is not None else STATIONS)
        # Plug-in points so apps can add their own demo signals (all must be pure functions of the sample index):
        #   extra_signals: list of callables render(center_hz, sample_rate, idx) -> complex64 array (len(idx)) or None
        #   extra_mpx: {station_freq_hz: callable(idx, sample_rate) -> float array}, added to the FM modulating
        #              signal of that station in units of full deviation (1.0 = 75 kHz); used for RDS.
        self.extra_signals: list = []
        self.extra_mpx: dict = {}
        self._rng = np.random.default_rng(seed)
        self._n = 0                      # samples produced
        self._t0 = 0.0
        self._phase = [0.0] * len(self.stations)    # FM phase accumulators
        self._opened = False
        self._lock = threading.Lock()

    def open(self, center_hz, sample_rate, gain=None, ppm=0) -> None:
        self.center_hz, self.sample_rate, self.gain, self.ppm = float(center_hz), int(sample_rate), gain, int(ppm)
        self._n = 0
        self._t0 = time.monotonic()
        self._eff_center, self._switch = self.center_hz, None
        self._opened = True

    def retune(self, center_hz: float) -> None:
        self.center_hz = float(center_hz)
        if self.retune_latency_samples:
            self._switch = (self._n + self.retune_latency_samples, self.center_hz)
        else:
            self._eff_center, self._switch = self.center_hz, None

    def set_gain(self, gain) -> None:
        self.gain = gain

    def set_ppm(self, ppm: int) -> None:
        self.ppm = int(ppm)

    def set_bias(self, on: bool) -> None:
        self.bias = bool(on)

    def set_sample_rate(self, rate: int) -> None:
        self.sample_rate = int(rate)
        self._t0 = time.monotonic() - self._n / self.sample_rate

    def close(self) -> None:
        self._opened = False

    def read(self, n: int) -> np.ndarray:
        if not self._opened:
            raise DeviceError("device is closed")
        fs = float(self.sample_rate)
        # like rtl_tcp: a retune only shows in the data after `retune_latency_samples` (data already in flight)
        sw = self._switch
        if sw is not None and sw[0] < self._n + n:
            k = max(0, sw[0] - self._n)
            parts = ([self._render(self._n, k, self._eff_center)] if k else [])
            self._eff_center, self._switch = sw[1], None
            parts.append(self._render(self._n + k, n - k, self._eff_center))
            x = np.concatenate(parts) if len(parts) > 1 else parts[0]
        else:
            x = self._render(self._n, n, self._eff_center)
        self._n += n
        if self.realtime:
            due = self._t0 + self._n / fs
            now = time.monotonic()
            if now < due:
                time.sleep(due - now)
            elif now - due > 1.0:          # consumer stalled: do not try to catch up with a burst
                self._t0 = now - self._n / fs
        return x

    def _render(self, n0: int, n: int, center: float) -> np.ndarray:
        fs = float(self.sample_rate)
        idx = np.arange(n0, n0 + n, dtype=np.int64)
        t_abs = idx / fs
        # slow local-oscillator drift: every signal shifts by err(t) = drift * sin(2 pi t / T)
        w = 2 * np.pi / self.drift_period_s
        lo_phase = self.lo_drift_hz / w * (1 - np.cos(w * t_abs)) * 2 * np.pi if self.lo_drift_hz else 0.0
        x = (self._rng.standard_normal(n, dtype=np.float32) + 1j * self._rng.standard_normal(n, dtype=np.float32)) \
            .astype(np.complex64) * np.float32(self.noise / np.sqrt(2))
        for i, (f, kind, amp, prog) in enumerate(self.stations):
            off = f - center
            if abs(off) > fs / 2 - 1000:
                continue
            k0 = int(np.floor(n0 * AUDIO_RATE / fs))
            k1 = int(np.ceil((n0 + n) * AUDIO_RATE / fs)) + 2
            grid = np.arange(k0, k1)
            a48 = program_audio(grid, "music" if prog == "music" else "speech", i + 1)
            a = np.interp(idx * (AUDIO_RATE / fs), grid, a48)
            carrier = 2 * np.pi * (np.mod(off * idx, fs) / fs)
            if kind == "am":
                x += (amp * (1 + 0.8 * a) * np.exp(1j * (carrier + lo_phase))).astype(np.complex64)
                continue
            dev = 75e3 if kind == "wfm" else 3e3
            if kind == "wfm" and f in self.extra_mpx:
                a = a + self.extra_mpx[f](idx, fs)
            ph = self._phase[i] + np.cumsum(2 * np.pi * dev / fs * a)
            self._phase[i] = float(np.mod(ph[-1], 2 * np.pi))
            x += (amp * np.exp(1j * (carrier + lo_phase + ph))).astype(np.complex64)
        for render in self.extra_signals:
            y = render(center, fs, idx)
            if y is not None:
                x += y.astype(np.complex64)
        return x


# ----------------------------------------------------------------------------------------------- manager

def _rtl_slot(d: dict) -> "Slot":
    return Slot(f"rtl{d['index']}", "rtl", f"RTL-SDR #{d['index']} ({d['name']})",
                (lambda i=d["index"]: RtlTcpDevice(device_index=i)), index=d["index"], serial=d["serial"])


def parse_address(addr: str) -> tuple[str, int]:
    """``host``, ``host:port`` or ``[ipv6]:port`` -> (host, port)."""
    m = re.fullmatch(r"(?:rtl_tcp://)?(?:\[([0-9A-Fa-f:.]+)\]|([A-Za-z0-9._-]+))(?::(\d{1,5}))?/?", str(addr or "").strip())
    port = int(m.group(3) or 1234) if m else 0
    if not m or not 0 < port < 65536:
        raise ValueError(f"not a valid address: {addr!r} (expected host:port)")
    return m.group(1) or m.group(2), port


def _other_slots(plutos: list[str], soapy: list[str] = ()) -> list["Slot"]:
    """HackRF, Pluto and SoapySDR slots (their tools are optional: no tool, no slot)."""
    from . import backends
    out = []
    for d in backends.list_hackrf_devices():
        out.append(Slot(f"hackrf{d['index']}", "hackrf", f"{d['name']} #{d['index']}",
                        (lambda d=d: backends.HackRfDevice(d["serial"], d["index"], d["name"])), index=d["index"], serial=d["serial"]))
    if backends.tools_available("pluto"):
        for d in backends.list_pluto_devices(plutos):
            out.append(Slot(f"pluto{d['index']}", "pluto", f"ADALM-Pluto #{d['index']} ({d['uri']})",
                            (lambda d=d: backends.PlutoDevice(d["uri"], d["index"], d["serial"])), index=d["index"], serial=d["serial"]))
    for d in backends.list_soapy_devices(list(soapy)):
        s = Slot(f"soapy{d['index']}", "soapy", d["name"], (lambda d=d: backends.SoapyDevice(d["args"], d["name"])),
                 index=d["index"], serial=d["serial"])
        out.append(s)
    return out


def list_rtl_devices(timeout: float = 6.0) -> list[dict]:
    """Enumerate RTL-SDR dongles with `rtl_test`.  Returns [{"index", "name", "serial"}].

    It is asked for a serial number that does not exist: it prints the list, finds no match and exits at once.  Without
    ``-d`` it would open the first free dongle and stream from it until the timeout, in the way of an app starting on it."""
    exe = shutil.which("rtl_test")
    if not exe:
        return []
    try:
        out = subprocess.run([exe, "-d", "websdr-list-only"], capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL)
        text = (out.stdout or "") + (out.stderr or "")
    except subprocess.TimeoutExpired as e:          # an old rtl_test that only takes an index opens device 0
        text = ((e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")) + \
               ((e.stderr or b"").decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or ""))
    except OSError:
        return []
    found = []
    for m in re.finditer(r"^\s*(\d+):\s*(.*?),\s*SN:\s*(\S*)\s*$", text, re.M):
        found.append({"index": int(m.group(1)), "name": m.group(2).strip(), "serial": m.group(3)})
    if not found:                                  # older tools: "0:  Realtek, RTL2838UHIDIR, SN: 00000001"
        for m in re.finditer(r"^\s*(\d+):\s*(.+)$", text, re.M):
            found.append({"index": int(m.group(1)), "name": m.group(2).strip(), "serial": ""})
    return found


# Tuning range of each kind of radio (Hz) and its place in the automatic choice: the simplest radio that does the job goes first,
# so a HackRF stays free for what only it can do (transmitting, above 1.7 GHz).
HW_RANGE = {"rtl": (24e6, 1766e6), "hackrf": (1e6, 6e9), "pluto": (325e6, 3.8e9)}
_KIND_ORDER = {"rtl": 0, "synthetic": 0, "pluto": 1, "soapy": 1, "hackrf": 2}
MAX_RATE = {"rtl": 2_400_000, "synthetic": 2_400_000, "hackrf": 20_000_000, "pluto": 4_000_000, "soapy": 8_000_000}      # what one radio delivers without loss


class Slot:
    """One physical (or synthetic, or remote) receiver the manager can lend to apps.

    ``label``, ``ppm``, ``reserved`` and ``band`` are the user's: a name, the crystal correction of this unit (added to whatever
    the app asks for), "only when chosen by hand" and the range (Hz) its antenna is good for.  ``bias``: power for an LNA through the antenna cable."""

    def __init__(self, id: str, kind: str, name: str, make, index: int | None = None, serial: str = "") -> None:
        self.id, self.kind, self.name, self.index, self.serial = id, kind, name, index, serial
        self.make = make                       # () -> SdrDevice (not opened)
        self.leases: "list[Lease]" = []        # several only when the apps share the receiver (see share.py)
        self.tuner = None                      # SharedTuner of this receiver, made when the first app that can share uses it
        self.remote = ""                       # "host:port" of an rtl_tcp server elsewhere
        self.present = True                    # False if it vanished at a rescan
        self.label = ""
        self.ppm = 0
        self.reserved = False
        self.band: tuple[float, float] | None = None
        self.antenna = ""                      # id in the catalogue of the Antennas tab
        self.bias = False

    @property
    def title(self) -> str:
        return self.label or self.id

    @property
    def has_bias(self) -> bool:
        """Can the bias tee be switched?  Whether the dongle really has one is not known: the chip only moves a pin."""
        return self.kind in ("rtl", "synthetic")

    @property
    def lease(self) -> "Lease | None":
        """The first (usually the only) lease."""
        return self.leases[0] if self.leases else None

    @lease.setter
    def lease(self, le: "Lease | None") -> None:
        self.leases = [le] if le is not None else []

    def lease_of(self, app) -> "Lease | None":
        return next((le for le in self.leases if le.app is app), None)

    def users(self) -> str:
        return ", ".join(str(getattr(le.app, "title", None) or "another app") for le in self.leases)

    def tunes(self, lo: float | None, hi: float | None = None) -> bool:
        """Can the hardware reach this frequency (or the whole range)?"""
        a, b = HW_RANGE.get(self.kind, (0.0, math.inf))
        return lo is None or (a <= lo and (hi or lo) <= b)

    def suits(self, lo: float | None, hi: float | None = None) -> bool:
        """... and is it inside the band the user gave to this receiver?"""
        return self.tunes(lo, hi) and (lo is None or self.band is None or (self.band[0] <= lo and (hi or lo) <= self.band[1]))

    def live(self) -> dict:
        """What the open device is doing: tuning and the share of the expected samples that really arrive."""
        opened = [d for le in self.leases for d in le.devices if getattr(d, "_is_open", False)]
        raw = self.tuner.raw if self.tuner is not None else None
        if raw is not None and opened:
            stale = time.monotonic() - max(raw._last_read, raw._opened_at) > 3.0
            return {"center_hz": raw.center_hz, "sample_rate": raw.sample_rate,
                    "flow": 0.0 if stale else min(raw._flow, *(d._flow for d in opened))}
        for d in reversed(opened):
            if d is not None:
                stale = time.monotonic() - max(d._last_read, d._opened_at) > 3.0
                return {"center_hz": d.center_hz, "sample_rate": d.sample_rate, "flow": 0.0 if stale else d._flow}
        return {"center_hz": None, "sample_rate": None, "flow": None}

    def info(self) -> dict:
        le = self.lease
        return {"id": self.id, "kind": self.kind, "name": self.name, "index": self.index, "serial": self.serial,
                "present": self.present, "label": self.label, "ppm": self.ppm, "antenna": self.antenna, "reserved": self.reserved,
                "bias": self.bias if self.has_bias else None,
                "band": list(self.band) if self.band else None, **self.live(),
                "owner": getattr(le.app, "id", None) if le else None, "remote": self.remote,
                "owners": [getattr(x.app, "id", None) for x in self.leases],
                "role": ("elastic" if le.elastic else "primary") if le else None}


class Lease:
    def __init__(self, app, slot: Slot, elastic: bool, on_revoke) -> None:
        self.app, self.slot, self.elastic, self.on_revoke = app, slot, elastic, on_revoke
        self.since = time.monotonic()
        self.need: tuple | None = None         # (centre, rate, width) of an app that can share the receiver, None = all for itself
        self.devices: list[SdrDevice] = []     # devices made for this lease by ``DeviceManager.new_device``


class DeviceManager:
    """Pool of receivers.  Apps *lease* slots:

    * ``await acquire(app, device=None, elastic=False, on_revoke=None) -> Slot``: a primary lease on a specific slot
      (``device`` = slot id, or the app's ``device_pref``) or on the best free one.  If nothing is free, the manager
      preempts: first elastic leases (their ``on_revoke(slot)`` is awaited, the holder must stop using the slot and
      release it), then the primary lease of an app nobody looks at any more, then the oldest one (``await app.deactivate()``,
      as in the single-dongle days).  An app with ``protected = True`` never loses its receiver to another one.
      ``freq_hz`` steers the automatic choice to a receiver that can tune there and whose antenna suits it.
      Re-acquiring the same slot is idempotent.
    * ``await acquire_extra(app, max_count, on_revoke)``: elastic leases on *free* slots only (never preempts anyone);
      for apps that can use more receivers when they are idle (the spectrum sweeper).
    * ``new_device(slot=None)``: a fresh, unopened `SdrDevice` for the slot (default: the slot of the last ``acquire``,
      which is valid right after ``await acquire`` with no await in between).
    * ``await release(app, slot=None)``: give back one slot (or all of the app's slots).

    With ``sharing`` an app that says what it needs (``share_need``) can join others on a receiver when one tuning covers them all;
    ``new_device`` then gives it a view of the shared radio.  Sharing is tried after the free receivers and before taking one away.
    """

    def __init__(self, factory=None, slots: list[Slot] | None = None, sharing: bool = False) -> None:
        self.sharing = sharing
        self._last_lease: Lease | None = None
        if slots is None:
            if factory is None:
                raise ValueError("DeviceManager needs a factory or a list of slots")
            p = factory()
            slots = [Slot("dev0", p.kind, p.name, factory, index=0)]
            self._probe: SdrDevice | None = p
        else:
            self._probe = None
        self.slots: list[Slot] = slots
        self._lock: asyncio.Lock | None = None
        self._last: Slot | None = None
        self._hw = False                       # True for a pool of real radios (rescan is meaningful)
        self._plutos: list[str] = []
        self._soapy: list[str] = []
        self.listeners: list = []              # callables notified (no args) on any lease change, from any thread
        self.events: collections.deque[dict] = collections.deque(maxlen=20)      # receivers taken from an app (for the UI)
        self._event_n = 0

    # ---- construction helpers
    @classmethod
    def demo(cls, n: int, install=None, sharing: bool = False) -> "DeviceManager":
        """`n` synthetic receivers (`install(device)` adds each app's demo signals)."""
        def maker(i):
            def make():
                d = SyntheticDevice(seed=i + 1)
                d.retune_latency_samples = 131072          # behave like rtl_tcp after a retune
                d.name = f"Demo SDR #{i}"
                if install:
                    install(d)
                return d
            return make
        return cls(sharing=sharing, slots=[Slot(f"demo{i}", "synthetic", f"Demo SDR #{i}", maker(i), index=i, serial=f"DEMO{i:04d}")
                          for i in range(max(1, n))])

    @classmethod
    def rtl(cls, indices: list[int] | None = None, scan: bool = True, plutos: list[str] | None = None,
            sharing: bool = False, remotes: list[str] | None = None, soapy: list[str] | None = None) -> "DeviceManager":
        """Pool of every radio found: RTL-SDR dongles (``indices`` limits them), HackRF One / Pro and ADALM-Pluto.
        ``plutos`` adds Pluto URIs (``ip:192.168.2.1``) that cannot be discovered."""
        found = list_rtl_devices() if scan else []
        if indices is not None:
            by = {d["index"]: d for d in found}
            found = [by.get(i, {"index": i, "name": "RTL-SDR", "serial": ""}) for i in indices]
        slots = [_rtl_slot(d) for d in found]
        if scan or plutos or soapy:
            slots += _other_slots(plutos or [], soapy or [])
        if not slots and not remotes:
            slots = [_rtl_slot({"index": 0, "name": "RTL-SDR", "serial": ""})]
        m = cls(slots=slots, sharing=sharing)
        m._hw, m._plutos, m._soapy = True, list(plutos or []), list(soapy or [])
        for addr in remotes or []:
            m.add_remote(addr)
        return m

    def add_remote(self, addr: str) -> Slot:
        """A receiver served by ``rtl_tcp`` on another machine (``host:port``, port 1234 by default)."""
        host, port = parse_address(addr)
        addr = f"{host}:{port}" if ":" not in host else f"[{host}]:{port}"
        s = next((s for s in self.slots if s.remote == addr), None)
        if s is None:
            n = 0
            while self.slot(f"net{n}") is not None:
                n += 1
            s = Slot(f"net{n}", "rtl", f"rtl_tcp at {addr}", lambda: RtlTcpDevice(host=host, port=port), serial=addr)
            s.remote = addr
            self.slots.append(s)
        self._notify()
        return s

    def remove_remote(self, slot: Slot) -> None:
        if not slot.remote:
            raise DeviceError(f"{slot.title} is not a remote receiver")
        if slot.leases:
            raise DeviceError(f"{slot.title} is in use by {slot.users()}: stop it first")
        self.slots.remove(slot)
        self._notify()

    def rescan(self) -> None:
        """Re-enumerate radios (hardware managers only); slots of vanished devices are marked absent."""
        if not self._hw:
            return
        self._merge([_rtl_slot(d) for d in list_rtl_devices()] + _other_slots(self._plutos, self._soapy))

    def _merge(self, found: list[Slot]) -> None:
        """Match the radios found now with the known slots.  A radio with a serial number of its own keeps its slot when its
        index moves (unplugging dongle 0 turns dongle 1 into 0); the others can only be matched by index."""
        def unique(slots):
            n = collections.Counter((s.kind, s.serial) for s in slots)
            return {(s.kind, s.serial): s for s in slots if s.serial and n[(s.kind, s.serial)] == 1}
        old, new = unique(self.slots), unique(found)
        pairs = {id(new[k]): old[k] for k in new if k in old}
        taken = {id(s) for s in pairs.values()}
        by_id = {s.id: s for s in self.slots}
        for f in found:
            s = by_id.get(f.id)
            if id(f) not in pairs and s is not None and id(s) not in taken and (not s.serial or not f.serial or s.serial == f.serial):
                pairs[id(f)] = s
                taken.add(id(s))
        for s in self.slots:
            s.present = id(s) in taken or bool(s.remote)
        ids = set(by_id)
        for f in found:
            s = pairs.get(id(f))
            if s is not None:
                s.index, s.name, s.serial, s.make = f.index, f.name, f.serial or s.serial, f.make
                continue
            n = f.index or 0
            while f"{f.kind}{n}" in ids:
                n += 1
            f.id = f"{f.kind}{n}"
            ids.add(f.id)
            self.slots.append(f)
        self._notify()

    def key(self, slot: Slot) -> str:
        """Name under which the settings of a receiver are stored: its serial number when that identifies it."""
        same = sum(1 for s in self.slots if s.kind == slot.kind and s.serial == slot.serial)
        return f"{slot.kind}:{slot.serial}" if slot.serial and same == 1 else slot.id

    # ---- queries
    def slot(self, id: str) -> Slot | None:
        return next((s for s in self.slots if s.id == id), None)

    def free_slots(self, lo: float | None = None, hi: float | None = None) -> list[Slot]:
        """Receivers an app may take without asking (not the reserved ones), optionally only those good for ``lo``..``hi`` Hz."""
        return [s for s in self.slots if s.lease is None and s.present and not s.reserved and s.suits(lo, hi)]

    def holds(self, app) -> list[Slot]:
        return [s for s in self.slots if s.lease_of(app)]

    @property
    def owner(self):
        """Compat: the app holding the first primary lease (single-dongle view)."""
        for s in self.slots:
            if s.lease and not s.lease.elastic:
                return s.lease.app
        return None

    def new_device(self, slot: Slot | None = None, app=None) -> SdrDevice:
        """``app``: whose lease it is for, needed only when it is not the app of the last ``acquire``."""
        slot = slot or self._last or self.slots[0]
        lease = slot.lease_of(app) if app is not None else (self._last_lease if self._last_lease in slot.leases else slot.lease)
        if lease is not None and lease.need is not None:
            from .share import SharedTuner, TunerView
            if slot.tuner is None:
                slot.tuner = SharedTuner(slot.kind, lambda: self._raw(slot))
            d = TunerView(slot.tuner, slot.kind, slot.name, str(getattr(lease.app, "title", "")), lease.need[2])
            self._guard(d, slot, view=True)
        else:
            d = self._raw(slot)
        d.slot_id = slot.id
        if lease is not None:
            lease.devices[:] = [x for x in lease.devices if not getattr(x, "_closed_once", False)]
            lease.devices.append(d)
        return d

    def _raw(self, slot: Slot) -> SdrDevice:
        d = slot.make()
        d.slot_id = slot.id
        self._guard(d, slot)
        return d

    @staticmethod
    def _guard(dev: SdrDevice, slot: Slot, view: bool = False) -> None:
        """Make ``open`` / ``close`` of a pooled device mutually exclusive and revocable.

        If the app that is opening the device loses its lease while ``open`` is still running (the user switched tabs
        quickly), the manager sets ``dev.revoked`` and calls ``close``: that waits for the open in flight, and the open
        then closes the hardware again and fails, so the next app never finds the dongle claimed by a zombie.

        The wrapper also adds the crystal correction of the slot to the ppm of the app and measures the sample flow.
        For the view of a shared radio (``view``) the correction is added by the radio itself."""
        life = threading.RLock()
        dev.revoked, dev._is_open, dev._flow, dev._opened_at = False, False, 1.0, 0.0
        raw_open, raw_close, raw_read, raw_ppm, raw_tune = dev.open, dev.close, dev.read, dev.set_ppm, dev.retune
        app_ppm = 0
        acc = [0, 0.0]                             # samples since, start of the measurement
        dev._last_read = 0.0

        def open(center_hz, sample_rate, gain=None, ppm=0):
            nonlocal app_ppm
            with life:
                if dev.revoked:
                    raise DeviceError("receiver taken by another application")
                app_ppm = int(ppm or 0)
                if slot.bias and not view:
                    dev.bias = True
                raw_open(center_hz, sample_rate, gain, app_ppm + (0 if view else slot.ppm))
                if not view and slot.bias != bool(getattr(dev, "bias", None)):               # switched while it was opening
                    dev.set_bias(slot.bias)
                dev._is_open, dev._opened_at = True, time.monotonic()
                acc[:] = [0, dev._opened_at]
                if dev.revoked:
                    dev._is_open = False
                    raw_close()
                    raise DeviceError("receiver taken by another application")

        def close():
            with life:
                dev._closed_once, dev._is_open = True, False
                raw_close()

        def read(n):
            x = raw_read(n)
            acc[0] += n
            now = dev._last_read = time.monotonic()
            if now - acc[1] >= 3.0:
                rate = acc[0] / ((now - acc[1]) * dev.sample_rate)
                dev._flow = 1.0 if rate > 0.97 else round(rate, 2)
                acc[:] = [0, now]
            return x

        def retune(center_hz):                     # scanners: the gap of a retune is not a loss, only steady reception is measured
            raw_tune(center_hz)
            acc[:] = [0, time.monotonic()]

        def set_ppm(ppm):
            nonlocal app_ppm
            app_ppm = int(ppm)
            raw_ppm(app_ppm + (0 if view else slot.ppm))

        dev.open, dev.close, dev.read, dev.set_ppm, dev.retune = open, close, read, set_ppm, retune
        dev.refresh_ppm = (lambda: dev.tuner.raw.refresh_ppm()) if view else (lambda: raw_ppm(app_ppm + slot.ppm))
        dev.refresh_bias = (lambda: dev.tuner.raw.refresh_bias()) if view else (lambda: dev.set_bias(slot.bias))

    def _notify(self) -> None:
        for cb in list(self.listeners):
            try:
                cb()
            except Exception:
                pass

    # ---- leasing
    async def _revoke(self, lease: Lease, by=None) -> None:
        app, slot = lease.app, lease.slot
        if not lease.elastic and by is not None and not self._winding_down(app):
            self._event_n += 1
            self.events.append({"n": self._event_n, "t": time.time(), "slot": slot.id, "receiver": slot.title,
                                "from": getattr(app, "id", None), "from_title": getattr(app, "title", None),
                                "to": getattr(by, "id", None), "to_title": getattr(by, "title", None)})
        for d in list(lease.devices):          # an ``open`` still running must fail instead of claiming the hardware
            d.revoked = True
        try:
            if lease.elastic and lease.on_revoke is not None:
                r = lease.on_revoke(slot)
                if asyncio.iscoroutine(r):
                    await r
            else:
                await app.deactivate()
        finally:
            # whatever the app left open (or is still opening) is closed before the next app touches the hardware
            loop = asyncio.get_running_loop()
            for d in list(lease.devices):
                try:
                    await loop.run_in_executor(None, d.close)
                except Exception:
                    pass
            lease.devices.clear()
            if lease in slot.leases:
                slot.leases.remove(lease)

    @staticmethod
    def _winding_down(app) -> bool:
        """The last browser left and the app only waits for its idle timer to stop."""
        return getattr(app, "_idle", None) is not None

    def can_share(self, app, slot: Slot) -> bool:
        """Could ``app`` join the apps that are using this receiver now, without disturbing them?"""
        others = [le for le in slot.leases if le.app is not app]
        need = self._need(app, slot) if others else None
        if need is None or not slot.present or any(le.need is None or le.elastic for le in others):
            return False
        from .share import plan
        needs = []
        for le in others:
            v = next((d for d in le.devices if getattr(d, "_is_open", False)), None)
            needs.append(v.need() if v is not None else le.need)
        raw = slot.tuner.raw if slot.tuner is not None else None
        return plan(slot.kind, needs + [need], (raw.center_hz, raw.sample_rate) if raw is not None else None) is not None

    def _need(self, app, slot: Slot) -> tuple | None:
        f = getattr(app, "share_need", None) if self.sharing else None
        n = f(slot) if f is not None else None
        return None if n is None else (float(n[0]), int(n[1]), float(n[2] or 0.8 * n[1]))

    def _choose(self, app, freq_hz: float | None) -> Slot:
        """Automatic choice.  In order: a free receiver good for the frequency, one that can be shared, an elastic lease, one held by an app nobody looks
        at, a free one whose antenna is meant for something else, the oldest lease.  Never a reserved receiver, never one of a
        protected app."""
        best = None
        for i, s in enumerate(self.slots):
            le = s.lease
            if not s.present or s.reserved or s.lease_of(app):
                continue
            share = le is not None and self.can_share(app, s)
            if not share and any(not x.elastic and getattr(x.app, "protected", False) for x in s.leases):
                continue
            if le is None:
                tier = 0
            elif share:
                tier = 0.5
            elif le.elastic:
                tier = 1
            elif all(self._winding_down(x.app) for x in s.leases):
                tier = 2
            else:
                tier = 4
            if not s.suits(freq_hz):
                tier = max(tier, 3) if tier < 4 else 5
            rank = (not s.tunes(freq_hz), tier, le.since if le and tier >= 2 else 0.0, _KIND_ORDER.get(s.kind, 1), i)
            if best is None or rank < best[0]:
                best = (rank, s)
        if best is None:
            raise DeviceError("no receiver available: the others are protected or reserved (see the receivers panel)"
                              if any(s.present for s in self.slots) else "no receiver connected")
        return best[1]

    def displaced(self, app, freq_hz: float | None = None) -> list:
        """The applications that would lose their receiver if ``app`` asked for one now, with the settings it has."""
        want = getattr(app, "device_pref", None)
        mine = self.holds(app)
        if want and want != "auto":
            target = self.slot(want)
            if target is None or not target.present:
                raise DeviceError(f"receiver {want!r} is not connected")
        else:
            target = mine[0] if mine else self._choose(app, freq_hz)
        if self.can_share(app, target):
            return []
        return [le.app for le in target.leases if le.app is not app and not le.elastic]

    async def acquire(self, app, device: str | None = None, elastic: bool = False, on_revoke=None,
                      freq_hz: float | None = None) -> Slot:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            want = device or getattr(app, "device_pref", None)
            if want == "auto":
                want = None
            mine = self.holds(app)
            target: Slot | None = None
            if want:
                target = self.slot(want)
                if target is None or not target.present:
                    raise DeviceError(f"receiver {target.title if target else want!r} is not connected (unknown or absent device)")
            elif mine:
                target = next((s for s in mine if not s.lease_of(app).elastic), mine[0])
            own = target.lease_of(app) if target is not None else None
            if own is not None:
                if own.elastic and not elastic:          # promote
                    own.elastic, own.on_revoke = False, None
                if len(target.leases) > 1 and not self.can_share(app, target):       # it wants something else now
                    await self._clear(target, app)
                own.need = None if elastic else self._need(app, target)
                self._last, self._last_lease = target, own
                return target
            if target is None:
                target = self._choose(app, freq_hz)
            if target.leases and (elastic or not self.can_share(app, target)):
                await self._clear(target, app)
            own = Lease(app, target, elastic, on_revoke)
            own.need = None if elastic else self._need(app, target)
            target.leases.append(own)
            self._last, self._last_lease = target, own
            self._notify()
            return target

    async def _clear(self, slot: Slot, app) -> None:
        """Take a receiver away from everybody but ``app``."""
        others = [le for le in slot.leases if le.app is not app]
        for le in others:
            if not le.elastic and getattr(le.app, "protected", False):
                raise DeviceError(f"receiver {slot.title} is protected by {getattr(le.app, 'title', 'another app')}")
        for le in others:
            if le in slot.leases:
                await self._revoke(le, by=app)

    async def acquire_extra(self, app, max_count: int, on_revoke, lo: float | None = None, hi: float | None = None) -> list[Slot]:
        """Elastic leases on free slots good for ``lo``..``hi`` Hz (never preempts)."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        got: list[Slot] = []
        async with self._lock:
            for s in sorted(self.free_slots(lo, hi), key=lambda s: _KIND_ORDER.get(s.kind, 1)):
                if len(got) >= max_count:
                    break
                s.lease = Lease(app, s, True, on_revoke)
                got.append(s)
            if got:
                self._notify()
        return got

    async def set_bias(self, slot: Slot, on: bool) -> list:
        """Switch the bias tee now, also when nobody uses the receiver.  Returns the apps to start again: those that drive the
        dongle with a program of their own (TETRA with ``rtl_sdr``, which knows nothing about the bias tee)."""
        if not slot.has_bias:
            raise ValueError(f"the bias tee of {slot.title} cannot be switched from here")
        if on and not slot.present:
            raise DeviceError(f"{slot.title} is not connected")
        if self._lock is None:
            self._lock = asyncio.Lock()
        loop = asyncio.get_running_loop()
        async with self._lock:                     # nobody can take the receiver meanwhile
            old, slot.bias = slot.bias, on
            try:
                devs = [d for le in slot.leases for d in le.devices if not getattr(d, "_closed_once", False)]
                if not devs and slot.present and not (on and slot.leases):
                    await loop.run_in_executor(None, self._bias_idle, slot, on)
                for d in [d for d in devs if d._is_open]:                  # one that is still opening looks at slot.bias itself
                    await loop.run_in_executor(None, d.refresh_bias)
            except Exception:
                slot.bias = old
                raise
            again = [le.app for le in slot.leases if not le.devices and not le.elastic] if on else []
        self._notify()
        return again

    @staticmethod
    def _bias_idle(slot: Slot, on: bool) -> None:
        d = slot.make()
        d.bias = on
        try:
            d.open(100e6, 1_024_000)
            if slot.remote:
                d.read(100_000)                    # time for the server to carry out the command before the connection ends
        finally:
            d.close()

    async def release(self, app, slot: Slot | None = None) -> None:
        changed = False
        for s in self.slots:
            le = s.lease_of(app)
            if le is not None and (slot is None or s is slot):
                s.leases.remove(le)
                changed = True
        if changed:
            self._notify()

    @staticmethod
    def _tool_ok(kind: str) -> bool:
        if kind == "rtl":
            return bool(RtlTcpDevice.available())
        from . import backends
        return backends.tools_available(kind)

    def info(self) -> dict:
        s0 = self.slots[0]
        owner = self.owner
        return {"kind": s0.kind, "name": s0.name if len(self.slots) == 1 else f"{len(self.slots)} receivers",
                "owner": getattr(owner, "id", None),
                "available": self._tool_ok(s0.kind),
                "devices": [s.info() for s in self.slots]}
