"""Transmit side of the HackRF One / Pro, through the ``hackrf_transfer`` command line tool (like the receive side).

``hackrf_transfer -t - -f <Hz> -s <rate> -x <txvga 0-47> -a <amp 0|1> [-d <serial>]`` reads signed 8-bit interleaved IQ from stdin.
A writer thread pulls chunks from a *source* (``websdr.apps.tx.sources``) and writes them to the tool's stdin, paced to the
sample rate (the pipe gives the rest of the back-pressure).

A transmission can only be started with an :class:`~websdr.apps.tx.gate.Authorization` issued by the gate for the frequency range
the source emits.  ``DemoTransmitter`` has the same interface but sends nothing: it records what it would have transmitted.
"""
from __future__ import annotations

import collections
import shutil
import subprocess
import threading
import time

import numpy as np

CHUNKS_PER_SEC = 20
LEAD_S = 0.25                       # how far ahead of real time samples may be written
STARTUP_CHECK_S = 0.4               # a missing / busy radio makes the tool exit at once
TX_GAIN_MAX = 47


class TxError(RuntimeError):
    pass


class Transmitter:
    """Common machinery: validation, authorisation check, writer thread, stop.  Subclasses provide the sink."""

    def __init__(self, label: str = "HackRF", on_end=None, realtime: bool = True) -> None:
        self.label, self.on_end, self.realtime = label, on_end, realtime
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.on_air = False
        self.started: float | None = None
        self.samples_sent = 0
        self.source = None
        self.reason: str | None = None
        self.error: str | None = None

    # ---- to provide
    def _open(self, freq_hz: int, rate: int, gain: int, amp: bool) -> None:
        raise NotImplementedError

    def _write(self, data: bytes) -> None:
        raise NotImplementedError

    def _finish(self, graceful: bool) -> None:
        raise NotImplementedError

    def _failure(self) -> str:
        return ""

    # ---- public
    def start(self, source, freq_hz: float, tx_gain: int, amp: bool, auth) -> None:
        from .apps.tx.gate import Authorization
        lo, hi = freq_hz + source.lo_offset_hz, freq_hz + source.hi_offset_hz
        if not isinstance(auth, Authorization) or not auth.covers(lo, hi):
            raise TxError("transmission was not authorised by the gate")
        gain = int(tx_gain)
        if not 0 <= gain <= TX_GAIN_MAX:
            raise TxError(f"TX gain must be 0-{TX_GAIN_MAX} dB")
        with self._lock:
            if self._thread is not None:
                raise TxError("already transmitting")
            self.source, self.samples_sent, self.reason, self.error = source, 0, None, None
            self._stop = threading.Event()
            try:
                self._open(int(round(freq_hz)), source.rate, gain, bool(amp))
            except Exception:
                self._finish(False)
                source.close()
                raise
            self.on_air, self.started = True, time.time()
            self._thread = threading.Thread(target=self._run, args=(source, self._stop), name="tx-writer", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 6.0) -> None:
        """Stop emitting now.  Safe to call at any time, any number of times."""
        self._stop.set()
        t = self._thread
        try:
            self._finish(False)                         # terminates the tool even if the writer is blocked on a full pipe
        except Exception:
            pass
        if t is not None and t is not threading.current_thread():
            t.join(timeout)

    def status(self) -> dict:
        return {"on_air": self.on_air, "started": self.started, "samples_sent": self.samples_sent,
                "elapsed_s": round(time.time() - self.started, 1) if self.on_air and self.started else 0.0,
                "reason": self.reason, "error": self.error}

    # ---- writer thread
    def _run(self, src, stop: threading.Event) -> None:
        reason, err = "finished", None
        chunk = max(1024, src.rate // CHUNKS_PER_SEC)
        t0, sent = time.monotonic(), 0
        try:
            while True:
                if stop.is_set():
                    reason = "stopped"
                    break
                data = src.read(chunk)
                if not data:
                    break
                self._write(data)
                sent += len(data) // 2
                self.samples_sent = sent
                if self.realtime:
                    ahead = sent / src.rate - (time.monotonic() - t0) - LEAD_S
                    if ahead > 0:
                        stop.wait(ahead)
        except (BrokenPipeError, ValueError, OSError):
            if stop.is_set():
                reason = "stopped"
            else:
                reason, err = "error", self._failure()
        except Exception as e:                           # a source that fails must still stop the emission
            reason, err = "error", str(e) or type(e).__name__
        finally:
            try:
                self._finish(reason == "finished")
            except Exception:
                pass
            src.close()
            self.on_air = False
            self.reason, self.error = reason, err
            self._thread = None
            cb = self.on_end
            if cb is not None:
                try:
                    cb(reason, err)
                except Exception:
                    pass


class HackRfTransmitter(Transmitter):
    tool = "hackrf_transfer"

    def __init__(self, serial: str = "", index: int = 0, label: str = "HackRF", **kw) -> None:
        super().__init__(label=label, **kw)
        self.serial, self.index = serial, index
        self._proc: subprocess.Popen | None = None
        self._err: collections.deque[str] = collections.deque(maxlen=12)
        self.command: list[str] = []

    @staticmethod
    def available() -> bool:
        return shutil.which("hackrf_transfer") is not None

    def _open(self, freq_hz: int, rate: int, gain: int, amp: bool) -> None:
        exe = shutil.which(self.tool)
        if not exe:
            raise TxError("hackrf_transfer not found (install the hackrf package)")
        cmd = [exe, "-t", "-", "-f", str(freq_hz), "-s", str(rate), "-x", str(gain), "-a", "1" if amp else "0"]
        if self.serial:
            cmd += ["-d", self.serial]
        self.command = cmd
        try:
            p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, bufsize=0)
        except OSError as e:
            raise TxError(f"could not start {cmd[0]}: {e}") from None
        self._proc = p
        self._err.clear()
        threading.Thread(target=self._drain, args=(p,), daemon=True, name="hackrf-tx-stderr").start()
        end = time.monotonic() + STARTUP_CHECK_S
        while time.monotonic() < end:
            if p.poll() is not None:
                raise TxError(self._failure())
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
        code = p.returncode if p is not None else "?"
        return (f"{self.tool} stopped ({tail or 'exit code %s' % code}); "
                "is the HackRF plugged in and not in use by another program?")

    def _write(self, data: bytes) -> None:
        p = self._proc
        if p is None or p.stdin is None:
            raise BrokenPipeError("transmitter is closed")
        p.stdin.write(data)

    def _finish(self, graceful: bool) -> None:
        with self._lock:
            p, self._proc = self._proc, None
        if p is None:
            return
        try:
            if p.stdin:
                p.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            if graceful:                                # end of data: let the tool play out its buffer
                p.wait(timeout=5)
            else:
                p.terminate()
                p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        except OSError:
            pass
        try:
            p.stderr.close()
        except (OSError, ValueError, AttributeError):
            pass


class DemoTransmitter(Transmitter):
    """Harmless stand-in for demo mode: emits nothing, keeps a summary of what it would have sent."""

    def __init__(self, label: str = "Demo", **kw) -> None:
        super().__init__(label=label, **kw)
        self.record: dict = {}
        self._open_flag = False

    def _open(self, freq_hz: int, rate: int, gain: int, amp: bool) -> None:
        self._open_flag = True
        self.record = {"freq_hz": freq_hz, "rate": rate, "tx_gain": gain, "amp": amp, "bytes": 0, "peak_offset_hz": None,
                       "rms_dbfs": None, "note": "demo: nothing is transmitted"}
        self.rate = rate

    def _write(self, data: bytes) -> None:
        if not self._open_flag:
            raise BrokenPipeError("closed")
        x = np.frombuffer(data, np.int8).astype(np.float32)
        z = x[0::2] + 1j * x[1::2]
        self.record["bytes"] += len(data)
        if len(z) >= 256:
            seg = z[:65536]
            sp = np.abs(np.fft.fft(seg * np.hanning(len(seg))))
            k = int(np.argmax(sp))
            self.record["peak_offset_hz"] = round(float(np.fft.fftfreq(len(seg), 1 / self.rate)[k]), 1)
            self.record["rms_dbfs"] = round(20 * np.log10(float(np.sqrt(np.mean(np.abs(z) ** 2))) / 127.0 + 1e-9), 1)

    def _finish(self, graceful: bool) -> None:
        self._open_flag = False
