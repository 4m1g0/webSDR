"""Receivers other than the RTL-SDR: HackRF One / HackRF Pro (``hackrf_transfer``) and ADALM-Pluto (libiio tools).

Both are driven through their command line tools, like the RTL-SDR (nothing to compile, no Python bindings):

* ``HackRfDevice``: one ``hackrf_transfer -r -`` child streams signed 8-bit IQ.  The tool cannot retune a running capture, so a
  retune / gain / rate change restarts it (about 0.2 s).  Tools: package ``hackrf`` (``hackrf_info``, ``hackrf_transfer``).
  The HackRF Pro uses the same protocol as the One; it needs a recent libhackrf (2025 or later) that knows the board.
* ``PlutoDevice``: ``iio_readdev`` streams the 16-bit IQ of ``cf-ad9361-lpc`` and ``iio_attr`` sets frequency, rate and gain on the
  running stream.  Tools: package ``libiio-utils`` / ``libiio`` (``iio_info``, ``iio_attr``, ``iio_readdev``).

The apps ask for 1-2.56 MS/s, below the minimum of these radios (HackRF ~2 MS/s, Pluto ~2.08 MS/s): the radio then runs at an
integer multiple of the requested rate and the stream is low-pass filtered and decimated here, so every app sees exactly the rate it
asked for.  Gain is the RTL-style single figure (dB, ``None`` = automatic) mapped onto the radio's gain stages.
"""
from __future__ import annotations

import collections
import math
import os
import re
import shutil
import subprocess
import threading
import time

import numpy as np

from .device import DeviceError, SdrDevice
from .dsp import FirDecimator, iq_from_int


class Decimator:
    """Streaming FIR low-pass + decimation by an integer ``k`` for blocks of exactly ``k * n`` samples."""

    def __init__(self, k: int) -> None:
        from scipy import signal
        self.k = int(k)
        self.taps = signal.firwin(16 * self.k + 1, 0.9 / self.k).astype(np.float32) if self.k > 1 else None
        self._fir = FirDecimator(self.taps, self.k) if self.k > 1 else None
        self._tail = np.zeros(len(self.taps) - 1, np.complex64) if self.k > 1 else None

    def __call__(self, x: np.ndarray) -> np.ndarray:
        if self.k == 1:
            return x
        h = len(self._tail)
        buf = np.concatenate((self._tail, x))
        self._tail = buf[len(buf) - h:].copy()
        return self._fir.run(buf, h, len(x) // self.k)


class StreamDevice(SdrDevice):
    """An IQ source fed by a child process writing raw samples to its stdout."""

    min_hw_rate = 2_000_000
    max_hw_rate = 20_000_000
    bytes_per_sample = 2                    # per complex sample
    retune_latency_samples = 32768
    tool = ""

    def __init__(self) -> None:
        super().__init__()
        self._proc: subprocess.Popen | None = None
        self._err: collections.deque[str] = collections.deque(maxlen=12)
        self._lock = threading.RLock()
        self._dec = Decimator(1)
        self.hw_rate = 0

    @classmethod
    def available(cls) -> bool:
        return shutil.which(cls.tool) is not None

    # ---- to be provided by the radios
    def _command(self) -> list[str]:
        raise NotImplementedError

    def _convert(self, raw: bytes) -> np.ndarray:
        raise NotImplementedError

    def _prepare(self) -> None:
        """Hook run before the stream child starts (radio configuration)."""

    # ---- rate / process handling
    def _choose_rate(self, rate: int) -> None:
        k = max(1, math.ceil(self.min_hw_rate / int(rate)))
        self.hw_rate = int(rate) * k
        if self.hw_rate > self.max_hw_rate:
            raise DeviceError(f"sample rate {rate} is not supported by this radio")
        self._dec = Decimator(k)

    def _spawn(self) -> None:
        self._prepare()
        cmd = self._command()
        try:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        except OSError as e:
            raise DeviceError(f"could not start {cmd[0]}: {e}") from None
        self._err.clear()
        threading.Thread(target=self._drain, args=(self._proc,), daemon=True, name=f"{self.tool}-stderr").start()
        end = time.monotonic() + 0.4
        while time.monotonic() < end:           # a missing / busy radio makes the tool exit at once
            if self._proc.poll() is not None:
                raise DeviceError(self._failure())
            time.sleep(0.02)

    def _drain(self, p: subprocess.Popen) -> None:
        try:
            for line in iter(p.stderr.readline, b""):
                self._err.append(line.decode(errors="replace").strip())
        except (OSError, ValueError):
            pass

    def _failure(self) -> str:
        p = self._proc
        time.sleep(0.05)
        tail = next((x for x in reversed(self._err) if x), "")
        return (f"{self.tool} stopped ({tail or 'exit code %s' % (p.returncode if p else '?')}); "
                "is the radio plugged in and not in use by another program?")

    def _halt(self) -> None:
        p, self._proc = self._proc, None
        if p is None:
            return
        try:
            p.terminate()
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        except OSError:
            pass
        for f in (p.stdout, p.stderr):
            try:
                f.close()
            except (OSError, ValueError, AttributeError):
                pass

    def _restart(self) -> None:
        with self._lock:
            self._halt()
            self._dec = Decimator(self._dec.k)         # filter history belongs to the old stream
            self._spawn()

    # ---- SdrDevice
    def open(self, center_hz, sample_rate, gain=None, ppm=0) -> None:
        with self._lock:
            if self._proc:
                return
            self.sample_rate, self.center_hz, self.gain, self.ppm = int(sample_rate), float(center_hz), gain, int(ppm)
            self._choose_rate(self.sample_rate)
            try:
                self._spawn()
            except Exception:
                self._halt()
                raise

    def read(self, n: int) -> np.ndarray:
        p = self._proc
        if p is None:
            raise DeviceError("device is closed")
        need = n * self._dec.k * self.bytes_per_sample
        buf = bytearray()
        try:
            while len(buf) < need:
                chunk = p.stdout.read(need - len(buf))
                if not chunk:
                    raise DeviceError(self._failure())
                buf += chunk
        except (OSError, ValueError):
            raise DeviceError("device is closed") from None
        return self._dec(self._convert(bytes(buf)))

    def set_ppm(self, ppm: int) -> None:
        self.ppm = int(ppm)
        self.retune(self.center_hz)

    def _lo(self) -> int:
        return int(round(self.center_hz * (1.0 + self.ppm * 1e-6)))

    def close(self) -> None:
        with self._lock:
            self._halt()


# ----------------------------------------------------------------------------------------------- HackRF

def _hackrf_gains(gain: float | None) -> tuple[int, int]:
    """RTL-style total gain (dB; None = automatic) -> (LNA dB in steps of 8, VGA dB in steps of 2)."""
    g = 40.0 if gain is None else max(0.0, float(gain))
    lna = int(min(40, 8 * round(g * 0.6 / 8)))
    vga = int(min(62, 2 * round(g * 0.4 / 2)))
    return lna, vga


class HackRfDevice(StreamDevice):
    kind = "hackrf"
    tool = "hackrf_transfer"
    min_hw_rate = 2_000_000
    max_hw_rate = 20_000_000
    bytes_per_sample = 2

    def __init__(self, serial: str = "", index: int = 0, label: str = "HackRF") -> None:
        super().__init__()
        self.serial, self.index = serial, index
        self.name = f"{label} #{index}"
        self.amp = os.environ.get("WEBSDR_HACKRF_AMP", "0") == "1"      # +14 dB RF amplifier, off unless asked for

    def _command(self) -> list[str]:
        exe = shutil.which("hackrf_transfer")
        if not exe:
            raise DeviceError("hackrf_transfer not found (install the hackrf package)")
        lna, vga = _hackrf_gains(self.gain)
        cmd = [exe, "-r", "-", "-f", str(self._lo()), "-s", str(self.hw_rate), "-l", str(lna), "-g", str(vga),
               "-a", "1" if self.amp else "0", "-b", str(int(self.hw_rate * 0.75))]
        if self.serial:
            cmd += ["-d", self.serial]
        return cmd

    def _convert(self, raw: bytes) -> np.ndarray:
        return iq_from_int(raw, np.int8, 128.0)

    def retune(self, center_hz: float) -> None:
        self.center_hz = float(center_hz)
        self._restart()

    def set_gain(self, gain: float | None) -> None:
        self.gain = gain
        self._restart()

    def set_sample_rate(self, rate: int) -> None:
        self.sample_rate = int(rate)
        self._choose_rate(self.sample_rate)
        self._restart()


def list_hackrf_devices(timeout: float = 6.0) -> list[dict]:
    """Boards reported by ``hackrf_info``: [{"index", "name", "serial"}] (One, Pro, ...)."""
    exe = shutil.which("hackrf_info")
    if not exe:
        return []
    try:
        out = subprocess.run([exe], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError):
        return []
    found = []
    for block in re.split(r"^\s*Index:\s*", (out.stdout or "") + "\n" + (out.stderr or ""), flags=re.M)[1:]:
        idx = re.match(r"(\d+)", block)
        ser = re.search(r"Serial number:\s*(\S+)", block)
        board = re.search(r"Board ID Number:\s*\d+\s*\(([^)]*)\)", block)
        found.append({"index": int(idx.group(1)) if idx else len(found), "serial": ser.group(1) if ser else "",
                      "name": (board.group(1).strip() if board else "HackRF")})
    return found


# ----------------------------------------------------------------------------------------------- ADALM-Pluto

class PlutoDevice(StreamDevice):
    kind = "pluto"
    tool = "iio_readdev"
    min_hw_rate = 2_100_000
    max_hw_rate = 20_000_000
    bytes_per_sample = 4
    retune_latency_samples = 131072
    BUFFER = 65536

    def __init__(self, uri: str = "ip:192.168.2.1", index: int = 0, serial: str = "") -> None:
        super().__init__()
        self.uri, self.index, self.serial = uri, index, serial
        self.name = f"ADALM-Pluto #{index} ({uri})"

    def _attr(self, channel: str, attr: str, value, inp: bool = False) -> None:
        exe = shutil.which("iio_attr")
        if not exe:
            raise DeviceError("iio_attr not found (install libiio-utils)")
        cmd = [exe, "-u", self.uri] + (["-i"] if inp else []) + ["-c", "ad9361-phy", channel, attr, str(value)]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=8, stdin=subprocess.DEVNULL)
        except (subprocess.TimeoutExpired, OSError) as e:
            raise DeviceError(f"Pluto {self.uri}: could not set {attr}: {e}") from None
        if r.returncode != 0:
            tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or [f"exit code {r.returncode}"]
            raise DeviceError(f"Pluto {self.uri}: could not set {attr}: {tail[0]}")

    def _apply_gain(self) -> None:
        if self.gain is None:
            self._attr("voltage0", "gain_control_mode", "slow_attack", inp=True)
        else:
            self._attr("voltage0", "gain_control_mode", "manual", inp=True)
            self._attr("voltage0", "hardwaregain", f"{min(73.0, max(0.0, float(self.gain))):.0f}", inp=True)

    def _prepare(self) -> None:
        self._attr("voltage0", "sampling_frequency", self.hw_rate, inp=True)
        self._attr("voltage0", "rf_bandwidth", int(self.hw_rate * 0.9), inp=True)
        self._attr("altvoltage0", "frequency", self._lo())
        self._apply_gain()

    def _command(self) -> list[str]:
        exe = shutil.which("iio_readdev")
        if not exe:
            raise DeviceError("iio_readdev not found (install libiio-utils)")
        return [exe, "-u", self.uri, "-b", str(self.BUFFER), "cf-ad9361-lpc", "voltage0", "voltage1"]

    def _convert(self, raw: bytes) -> np.ndarray:
        return iq_from_int(raw, "<i2", 2048.0)                                 # 12-bit samples in 16-bit words

    def retune(self, center_hz: float) -> None:
        self.center_hz = float(center_hz)
        self._attr("altvoltage0", "frequency", self._lo())

    def set_gain(self, gain: float | None) -> None:
        self.gain = gain
        self._apply_gain()

    def set_sample_rate(self, rate: int) -> None:
        self.sample_rate = int(rate)
        self._choose_rate(self.sample_rate)
        self._restart()


def list_pluto_devices(extra_uris: list[str] | None = None, timeout: float = 8.0) -> list[dict]:
    """ADALM-Pluto contexts seen by ``iio_info -s`` (USB and network), plus any explicit ``--pluto`` URIs."""
    found: list[dict] = []
    exe = shutil.which("iio_info")
    if exe:
        try:
            out = subprocess.run([exe, "-s"], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
            text = (out.stdout or "") + "\n" + (out.stderr or "")
        except (subprocess.TimeoutExpired, OSError):
            text = ""
        for line in text.splitlines():
            if not re.search(r"pluto", line, re.I):
                continue
            uri = re.search(r"\[((?:usb|ip|local):[^\]]+)\]", line)
            if not uri:
                continue
            ser = re.search(r"serial=([^,\s\]]+)", line)
            found.append({"uri": uri.group(1), "serial": ser.group(1) if ser else ""})
    for u in extra_uris or []:
        if u not in {f["uri"] for f in found}:
            found.append({"uri": u, "serial": ""})
    for i, f in enumerate(found):
        f["index"] = i
    return found


# ----------------------------------------------------------------------------------------------- SoapySDR

# radios this program already drives by itself, and things that are not radios
SOAPY_SKIP = {"rtlsdr", "hackrf", "plutosdr", "audio", "null"}


def _soapy():
    """The SoapySDR Python module, or None.  It comes with the system packages (python3-soapysdr), not from PyPI."""
    try:
        import SoapySDR
        return SoapySDR
    except ImportError:
        return None


class SoapyDevice(SdrDevice):
    """Any radio with a SoapySDR driver: Airspy, SDRplay, LimeSDR, USRP... and SoapyRemote servers on other machines.

    A radio that cannot run at the rate an app wants (many only have a few) runs at the next one above and is resampled here."""

    kind = "soapy"
    retune_latency_samples = 131072

    def __init__(self, args: str, name: str = "") -> None:
        super().__init__()
        self.args, self.name = args, name or f"SoapySDR ({args})"
        self._dev = self._stream = None
        self._lock = threading.RLock()
        self._map, self._left, self.hw_rate = None, np.zeros(0, np.complex64), 0

    @staticmethod
    def available() -> bool:
        return _soapy() is not None

    def _choose_rate(self, rate: int) -> None:
        from .share import BandMapper
        S = _soapy()
        rng = [(float(r.minimum()), float(r.maximum())) for r in self._dev.getSampleRateRange(S.SOAPY_SDR_RX, 0)]
        up = [max(lo, rate) for lo, hi in rng if hi >= rate]
        if rng and not up:
            raise DeviceError(f"{self.name}: {rate / 1e6:g} MS/s is more than this radio can do")
        self._dev.setSampleRate(S.SOAPY_SDR_RX, 0, float(min(up) if up else rate))
        self.hw_rate = int(round(self._dev.getSampleRate(S.SOAPY_SDR_RX, 0)))
        self._map = None if self.hw_rate == rate else BandMapper(self.hw_rate, rate)
        self._left = np.zeros(0, np.complex64)

    def _call(self, f):
        with self._lock:
            if self._dev is None:
                raise DeviceError("device is closed")
            try:
                return f(self._dev, _soapy())
            except DeviceError:
                raise
            except Exception as e:
                raise DeviceError(f"{self.name}: {e}") from None

    def open(self, center_hz, sample_rate, gain=None, ppm=0) -> None:
        S = _soapy()
        if S is None:
            raise DeviceError("the SoapySDR Python module is not installed (package python3-soapysdr)")
        with self._lock:
            if self._dev is not None:
                return
            try:
                self._dev = S.Device(self.args)
            except Exception as e:
                raise DeviceError(f"{self.name}: {e}") from None
            try:
                self.sample_rate, self.ppm = int(sample_rate), int(ppm)
                self._call(lambda d, S: self._choose_rate(self.sample_rate))
                self.set_gain(gain)
                self.retune(center_hz)
                self._stream = self._call(lambda d, S: d.setupStream(S.SOAPY_SDR_RX, S.SOAPY_SDR_CF32, [0]))
                self._call(lambda d, S: d.activateStream(self._stream))
            except Exception:
                self.close()
                raise

    def read(self, n: int) -> np.ndarray:
        if self._stream is None:
            raise DeviceError("device is closed")
        parts, got = [self._left], len(self._left)
        buf = np.empty(65536, np.complex64)
        quiet = time.monotonic()
        while got < n:
            r = self._call(lambda d, S: d.readStream(self._stream, [buf], len(buf), timeoutUs=100_000).ret)
            if r > 0:
                x = buf[:r].copy()
                x = x if self._map is None else self._map.process(x)
                parts.append(x)
                got += len(x)
                quiet = time.monotonic()
            elif r not in (0, -1, -4) or time.monotonic() - quiet > 5.0:        # -1: timeout, -4: overflow (samples lost, goes on)
                raise DeviceError(f"{self.name}: the stream stopped (code {r})")
            else:
                time.sleep(0.001)                       # lets a control call take the lock
        x = np.concatenate(parts)
        self._left = x[n:].copy()
        return x[:n]

    def retune(self, center_hz: float) -> None:
        self.center_hz = float(center_hz)
        self._call(lambda d, S: d.setFrequency(S.SOAPY_SDR_RX, 0, self.center_hz * (1.0 + self.ppm * 1e-6)))

    def set_ppm(self, ppm: int) -> None:
        self.ppm = int(ppm)
        self.retune(self.center_hz)

    def set_gain(self, gain: float | None) -> None:
        def f(d, S):
            auto = d.hasGainMode(S.SOAPY_SDR_RX, 0)
            if auto:
                d.setGainMode(S.SOAPY_SDR_RX, 0, gain is None)
            if gain is not None or not auto:
                r = d.getGainRange(S.SOAPY_SDR_RX, 0)
                g = 0.6 * r.maximum() if gain is None else float(gain)
                d.setGain(S.SOAPY_SDR_RX, 0, float(min(r.maximum(), max(r.minimum(), g))))
        self._call(f)
        self.gain = gain

    def set_sample_rate(self, rate: int) -> None:
        def f(d, S):
            d.deactivateStream(self._stream)
            self._choose_rate(int(rate))
            d.activateStream(self._stream)
        self._call(f)
        self.sample_rate = int(rate)

    def close(self) -> None:
        with self._lock:
            d, st, self._dev, self._stream = self._dev, self._stream, None, None
            if d is not None and st is not None:
                try:
                    d.deactivateStream(st)
                    d.closeStream(st)
                except Exception:
                    pass


def list_soapy_devices(extra: list[str] | None = None) -> list[dict]:
    """Radios SoapySDR finds that are not driven natively, plus explicit ``--soapy`` device strings
    (``driver=remote,remote=tcp://192.168.1.20``): [{"index", "name", "args", "serial"}]."""
    S = _soapy()
    if S is None:
        return []
    found: list[dict] = []
    try:
        for r in S.Device.enumerate():
            d = dict(r)
            if d.get("driver", "").lower() in SOAPY_SKIP or not d.get("driver"):
                continue
            keys = [k for k in ("driver", "remote", "remote:driver", "serial", "device_id") if d.get(k)]
            found.append({"name": d.get("label") or d["driver"], "serial": d.get("serial", ""),
                          "args": ",".join(f"{k}={d[k]}" for k in keys)})
    except Exception:                                  # a broken driver module must not take the others down
        pass
    for a in extra or []:
        if a not in {f["args"] for f in found}:
            found.append({"name": f"SoapySDR ({a})", "serial": a, "args": a})
    for i, f in enumerate(found):
        f["index"] = i
    return found


def tools_available(kind: str) -> bool:
    if kind == "soapy":
        return SoapyDevice.available()
    if kind == "hackrf":
        return shutil.which("hackrf_transfer") is not None
    if kind == "pluto":
        return all(shutil.which(t) for t in ("iio_attr", "iio_readdev"))
    return True
