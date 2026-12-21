"""SDR hardware abstraction: rtl_tcp client, synthetic demo device and the ownership manager."""
from __future__ import annotations

import asyncio
import shutil
import re
import socket
import struct
import subprocess
import threading
import time

import numpy as np


class DeviceError(RuntimeError):
    pass


class SdrDevice:
    """Abstract IQ source. `read` blocks and returns exactly n complex64 samples (|x| <= ~1)."""

    kind = "abstract"
    name = "SDR device"

    def __init__(self) -> None:
        self.sample_rate = 2_400_000
        self.center_hz = 100e6
        self.gain: float | None = None
        self.ppm = 0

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

    def set_sample_rate(self, rate: int) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass

    @staticmethod
    def available() -> bool:
        return True


# ----------------------------------------------------------------------------------------------- rtl_tcp

CMD_FREQ, CMD_RATE, CMD_GAIN_MODE, CMD_GAIN, CMD_PPM, CMD_AGC = 0x01, 0x02, 0x03, 0x04, 0x05, 0x08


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
            self._proc = subprocess.Popen([exe, "-a", host, "-p", str(port), "-d", str(self.device_index)],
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
        buf = bytearray()
        s = self._sock
        if s is None:
            raise DeviceError("device is closed")
        while len(buf) < n:
            try:
                chunk = s.recv(n - len(buf))
            except OSError as e:
                raise DeviceError(f"rtl_tcp read failed: {e}") from None
            if not chunk:
                raise DeviceError("rtl_tcp closed the connection")
            buf += chunk
        return bytes(buf)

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
        raw = np.frombuffer(self._recv_exact(2 * n), dtype=np.uint8)
        iq = (raw.astype(np.float32) - 127.5) / 127.5
        return iq[0::2] + 1j * iq[1::2]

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

def list_rtl_devices(timeout: float = 6.0) -> list[dict]:
    """Enumerate RTL-SDR dongles with `rtl_test` (it prints the list before it tries to open device 0, so the list
    is available even when the dongle is in use).  Returns [{"index", "name", "serial"}]."""
    exe = shutil.which("rtl_test")
    if not exe:
        return []
    try:
        out = subprocess.run([exe], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        text = (out.stdout or "") + (out.stderr or "")
    except subprocess.TimeoutExpired as e:          # rtl_test keeps running when it manages to open the device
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


class Slot:
    """One physical (or synthetic) receiver the manager can lend to apps."""

    def __init__(self, id: str, kind: str, name: str, make, index: int | None = None, serial: str = "") -> None:
        self.id, self.kind, self.name, self.index, self.serial = id, kind, name, index, serial
        self.make = make                       # () -> SdrDevice (not opened)
        self.lease: "Lease | None" = None
        self.present = True                    # False if it vanished at a rescan

    def info(self) -> dict:
        le = self.lease
        return {"id": self.id, "kind": self.kind, "name": self.name, "index": self.index, "serial": self.serial,
                "present": self.present,
                "owner": getattr(le.app, "id", None) if le else None,
                "role": ("elastic" if le.elastic else "primary") if le else None}


class Lease:
    def __init__(self, app, slot: Slot, elastic: bool, on_revoke) -> None:
        self.app, self.slot, self.elastic, self.on_revoke = app, slot, elastic, on_revoke
        self.since = time.monotonic()


class DeviceManager:
    """Pool of receivers.  Apps *lease* slots:

    * ``await acquire(app, device=None, elastic=False, on_revoke=None) -> Slot``: a primary lease on a specific slot
      (``device`` = slot id, or the app's ``device_pref``) or on the best free one.  If nothing is free, the manager
      preempts: first elastic leases (their ``on_revoke(slot)`` is awaited, the holder must stop using the slot and
      release it), then the oldest primary lease of another app (``await app.deactivate()``, as in the single-dongle
      days).  Re-acquiring the same slot is idempotent.
    * ``await acquire_extra(app, max_count, on_revoke)``: elastic leases on *free* slots only (never preempts anyone);
      for apps that can use more receivers when they are idle (the spectrum sweeper).
    * ``new_device(slot=None)``: a fresh, unopened `SdrDevice` for the slot (default: the slot of the last ``acquire``,
      which is valid right after ``await acquire`` with no await in between).
    * ``await release(app, slot=None)``: give back one slot (or all of the app's slots).
    """

    def __init__(self, factory=None, slots: list[Slot] | None = None) -> None:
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
        self.listeners: list = []              # callables notified (no args) on any lease change

    # ---- construction helpers
    @classmethod
    def demo(cls, n: int, install=None) -> "DeviceManager":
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
        return cls(slots=[Slot(f"demo{i}", "synthetic", f"Demo SDR #{i}", maker(i), index=i, serial=f"DEMO{i:04d}")
                          for i in range(max(1, n))])

    @classmethod
    def rtl(cls, indices: list[int] | None = None, scan: bool = True) -> "DeviceManager":
        found = list_rtl_devices() if scan else []
        if indices is not None:
            by = {d["index"]: d for d in found}
            found = [by.get(i, {"index": i, "name": "RTL-SDR", "serial": ""}) for i in indices]
        if not found:
            found = [{"index": 0, "name": "RTL-SDR", "serial": ""}]
        slots = [Slot(f"rtl{d['index']}", "rtl", f"RTL-SDR #{d['index']} ({d['name']})",
                      (lambda i=d["index"]: RtlTcpDevice(device_index=i)), index=d["index"], serial=d["serial"])
                 for d in found]
        return cls(slots=slots)

    def rescan(self) -> None:
        """Re-enumerate dongles (rtl managers only); slots of vanished devices are marked absent."""
        if not self.slots or self.slots[0].kind != "rtl":
            return
        found = {d["index"]: d for d in list_rtl_devices()}
        for s in self.slots:
            s.present = s.index in found
        known = {s.index for s in self.slots}
        for i, d in found.items():
            if i not in known:
                self.slots.append(Slot(f"rtl{i}", "rtl", f"RTL-SDR #{i} ({d['name']})",
                                       (lambda i=i: RtlTcpDevice(device_index=i)), index=i, serial=d["serial"]))
        self._notify()

    # ---- queries
    def slot(self, id: str) -> Slot | None:
        return next((s for s in self.slots if s.id == id), None)

    def free_slots(self) -> list[Slot]:
        return [s for s in self.slots if s.lease is None and s.present]

    def holds(self, app) -> list[Slot]:
        return [s for s in self.slots if s.lease and s.lease.app is app]

    @property
    def owner(self):
        """Compat: the app holding the first primary lease (single-dongle view)."""
        for s in self.slots:
            if s.lease and not s.lease.elastic:
                return s.lease.app
        return None

    def new_device(self, slot: Slot | None = None) -> SdrDevice:
        slot = slot or self._last or self.slots[0]
        d = slot.make()
        d.slot_id = slot.id
        return d

    def _notify(self) -> None:
        for cb in list(self.listeners):
            try:
                cb()
            except Exception:
                pass

    # ---- leasing
    async def _revoke(self, lease: Lease) -> None:
        app, slot = lease.app, lease.slot
        try:
            if lease.elastic and lease.on_revoke is not None:
                r = lease.on_revoke(slot)
                if asyncio.iscoroutine(r):
                    await r
            else:
                await app.deactivate()
        finally:
            if slot.lease is lease:
                slot.lease = None

    async def acquire(self, app, device: str | None = None, elastic: bool = False, on_revoke=None) -> Slot:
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
                    raise DeviceError(f"unknown or absent device {want!r}")
            elif mine:
                target = next((s for s in mine if not s.lease.elastic), mine[0])
            if target is not None and target.lease and target.lease.app is app:
                if target.lease.elastic and not elastic:          # promote
                    target.lease.elastic, target.lease.on_revoke = False, None
                self._last = target
                return target
            if target is None:
                free = self.free_slots()
                target = free[0] if free else None
            if target is None:                                    # nothing free: preempt
                victims = [s.lease for s in self.slots if s.lease and s.present and s.lease.app is not app]
                victims.sort(key=lambda le: (not le.elastic, le.since))
                if not victims:
                    raise DeviceError("no receiver available")
                target = victims[0].slot
            if target.lease is not None and target.lease.app is not app:
                await self._revoke(target.lease)
            target.lease = Lease(app, target, elastic, on_revoke)
            self._last = target
            self._notify()
            return target

    async def acquire_extra(self, app, max_count: int, on_revoke) -> list[Slot]:
        """Elastic leases on free slots (never preempts)."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        got: list[Slot] = []
        async with self._lock:
            for s in self.free_slots():
                if len(got) >= max_count:
                    break
                s.lease = Lease(app, s, True, on_revoke)
                got.append(s)
            if got:
                self._notify()
        return got

    async def release(self, app, slot: Slot | None = None) -> None:
        changed = False
        for s in self.slots:
            if s.lease and s.lease.app is app and (slot is None or s is slot):
                s.lease = None
                changed = True
        if changed:
            self._notify()

    def info(self) -> dict:
        s0 = self.slots[0]
        owner = self.owner
        return {"kind": s0.kind, "name": s0.name if len(self.slots) == 1 else f"{len(self.slots)} receptores",
                "owner": getattr(owner, "id", None),
                "available": bool(RtlTcpDevice.available()) if s0.kind == "rtl" else True,
                "devices": [s.info() for s in self.slots]}
