"""Sample sources for the transmitter: signal generators and the IQ file player.

Every source has ``rate`` (samples/s) and ``read(n) -> bytes``: ``n`` complex samples as interleaved signed 8-bit I/Q (what
``hackrf_transfer -t -`` takes), or ``b""`` once the source is finished.  Generators work in float64 phase so they stay
coherent for hours; ``level_dbfs`` is the peak amplitude relative to the 8-bit full scale (127)."""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

FULL_SCALE = 127.0
RATE_MIN, RATE_MAX = 2_000_000, 20_000_000
DEFAULT_RATE = 2_000_000
TWO_PI = 2.0 * np.pi


def to_int8(z: np.ndarray, level_dbfs: float = 0.0) -> bytes:
    """Complex samples with |z| <= 1 -> interleaved int8 scaled to ``level_dbfs``."""
    amp = FULL_SCALE * 10.0 ** (level_dbfs / 20.0)
    out = np.empty(2 * len(z), np.int8)
    out[0::2] = np.clip(np.rint(z.real * amp), -127, 127)
    out[1::2] = np.clip(np.rint(z.imag * amp), -127, 127)
    return out.tobytes()


class Source:
    rate = DEFAULT_RATE
    lo_offset_hz = 0.0                     # lowest / highest emitted offset from the centre frequency
    hi_offset_hz = 0.0

    def __init__(self, rate: int = DEFAULT_RATE, duration_s: float | None = None) -> None:
        if not RATE_MIN <= int(rate) <= RATE_MAX:
            raise ValueError(f"sample rate must be between {RATE_MIN / 1e6:g} and {RATE_MAX / 1e6:g} MS/s")
        self.rate = int(rate)
        self.remaining = None if duration_s is None else int(round(float(duration_s) * self.rate))
        if self.remaining is not None and self.remaining <= 0:
            raise ValueError("duration must be positive")
        self._n = 0                         # samples produced so far

    def read(self, n: int) -> bytes:
        if self.remaining is not None:
            n = min(n, self.remaining)
            if n <= 0:
                return b""
            self.remaining -= n
        data = self._make(n)
        self._n += n
        return data

    def _make(self, n: int) -> bytes:
        raise NotImplementedError

    def close(self) -> None:
        pass


class ToneSource(Source):
    """A complex exponential at ``offset_hz`` from the centre frequency; offset 0 is an unmodulated carrier (CW)."""

    def __init__(self, offset_hz: float = 0.0, level_dbfs: float = -6.0, **kw) -> None:
        super().__init__(**kw)
        if abs(offset_hz) > self.rate * 0.45:
            raise ValueError("tone offset must be within 45% of the sample rate")
        self.offset_hz, self.level = float(offset_hz), float(level_dbfs)
        self.lo_offset_hz = self.hi_offset_hz = self.offset_hz
        self._ph = 0.0

    def _make(self, n: int) -> bytes:
        w = TWO_PI * self.offset_hz / self.rate
        z = np.exp(1j * (self._ph + w * np.arange(n, dtype=np.float64)))
        self._ph = (self._ph + w * n) % TWO_PI
        return to_int8(z, self.level)


class FmSource(Source):
    """Narrow FM: a test tone (or a 16-bit PCM WAV file, looped) frequency-modulates a carrier at the centre frequency."""

    MAX_WAV_SECONDS = 1200

    def __init__(self, deviation_hz: float = 5000.0, audio_hz: float = 1000.0, wav_path: str | None = None,
                 level_dbfs: float = -6.0, **kw) -> None:
        super().__init__(**kw)
        if not 0 < deviation_hz <= 200_000:
            raise ValueError("deviation must be between 0 and 200 kHz")
        self.dev, self.af, self.level = float(deviation_hz), float(audio_hz), float(level_dbfs)
        if not 0 < self.af <= 20_000:
            raise ValueError("audio frequency must be between 0 and 20 kHz")
        self.lo_offset_hz, self.hi_offset_hz = -self.dev, self.dev
        self._ph = 0.0
        self.wav = _load_wav(wav_path) if wav_path else None
        self.wav_rate = self.wav[1] if self.wav else 0

    def _audio(self, n: int) -> np.ndarray:
        idx = self._n + np.arange(n, dtype=np.float64)
        if self.wav is None:
            return np.sin(TWO_PI * self.af * idx / self.rate)
        data, wr = self.wav
        pos = (idx * wr / self.rate) % len(data)
        return np.interp(pos, np.arange(len(data) + 1), np.append(data, data[0])).astype(np.float64)

    def _make(self, n: int) -> bytes:
        inst = self.dev * self._audio(n)                                    # instantaneous deviation in Hz
        ph = self._ph + TWO_PI * np.cumsum(inst) / self.rate
        self._ph = float(ph[-1] % TWO_PI)
        return to_int8(np.exp(1j * ph), self.level)


def _load_wav(path: str) -> tuple[np.ndarray, int]:
    try:
        with wave.open(str(path), "rb") as w:
            ch, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            if width != 2:
                raise ValueError("only 16-bit PCM WAV files are supported")
            if frames / rate > FmSource.MAX_WAV_SECONDS:
                raise ValueError("WAV file longer than 20 minutes")
            raw = w.readframes(frames)
    except (wave.Error, EOFError, OSError) as e:
        raise ValueError(f"cannot read WAV file: {e}") from None
    x = np.frombuffer(raw, dtype="<i2").astype(np.float64).reshape(-1, ch).mean(axis=1)
    if len(x) < 2:
        raise ValueError("WAV file is empty")
    peak = float(np.max(np.abs(x))) or 1.0
    return x / peak, int(rate)


class SweepSource(Source):
    """Linear sweep from ``start_hz`` to ``stop_hz`` (offsets from the centre frequency), repeated every ``period_s``."""

    def __init__(self, start_hz: float = -500_000.0, stop_hz: float = 500_000.0, period_s: float = 1.0,
                 level_dbfs: float = -6.0, **kw) -> None:
        super().__init__(**kw)
        if max(abs(start_hz), abs(stop_hz)) > self.rate * 0.45:
            raise ValueError("sweep limits must be within 45% of the sample rate")
        if start_hz == stop_hz:
            raise ValueError("sweep start and stop must differ")
        if not 0.01 <= period_s <= 3600:
            raise ValueError("sweep period must be between 0.01 s and 1 hour")
        self.f0, self.f1, self.period, self.level = float(start_hz), float(stop_hz), float(period_s), float(level_dbfs)
        self.lo_offset_hz, self.hi_offset_hz = min(self.f0, self.f1), max(self.f0, self.f1)
        self._ph = 0.0

    def freqs(self, n: int) -> np.ndarray:
        t = (self._n + np.arange(n, dtype=np.float64)) / self.rate
        frac = (t % self.period) / self.period
        return self.f0 + (self.f1 - self.f0) * frac

    def _make(self, n: int) -> bytes:
        ph = self._ph + TWO_PI * np.cumsum(self.freqs(n)) / self.rate
        self._ph = float(ph[-1] % TWO_PI)
        return to_int8(np.exp(1j * ph), self.level)


# ----------------------------------------------------------------------------------------------- IQ file player

FORMATS = {                                   # name -> bytes per complex sample
    "cs8": 2, "cu8": 2, "cs16": 4, "cf32": 8,
}
EXTENSIONS = {".cs8": "cs8", ".bin": "cs8", ".cu8": "cu8", ".cs16": "cs16", ".cf32": "cf32"}


def guess_format(path: str) -> str:
    fmt = EXTENSIONS.get(Path(path).suffix.lower())
    if fmt is None:
        raise ValueError("unknown IQ file type (use .cs8, .bin, .cu8, .cs16 or .cf32, or choose the format)")
    return fmt


def convert(raw: bytes, fmt: str) -> bytes:
    """Raw file bytes (a whole number of samples) -> interleaved int8."""
    if fmt == "cs8":
        return raw
    if fmt == "cu8":
        return (np.frombuffer(raw, np.uint8).astype(np.int16) - 128).clip(-127, 127).astype(np.int8).tobytes()
    if fmt == "cs16":
        return (np.frombuffer(raw, "<i2").astype(np.int32) >> 8).clip(-127, 127).astype(np.int8).tobytes()
    if fmt == "cf32":
        return np.clip(np.rint(np.frombuffer(raw, "<f4") * FULL_SCALE), -127, 127).astype(np.int8).tobytes()
    raise ValueError(f"unsupported format {fmt!r}")


class FileSource(Source):
    """Plays an IQ file once or in a loop.  The file's sample rate is not stored in it: the user gives it."""

    def __init__(self, path: str, fmt: str | None = None, loop: bool = False, **kw) -> None:
        kw.setdefault("rate", 2_600_000)
        super().__init__(**kw)
        self.path, self.fmt, self.loop = str(path), fmt or guess_format(path), bool(loop)
        if self.fmt not in FORMATS:
            raise ValueError(f"unsupported format {self.fmt!r}")
        self.bps = FORMATS[self.fmt]
        try:
            self.f = open(self.path, "rb")
            self.size = Path(self.path).stat().st_size
        except OSError as e:
            raise ValueError(f"cannot open IQ file: {e.strerror or e}") from None
        if self.size < self.bps:
            self.f.close()
            raise ValueError("IQ file is empty")
        self.lo_offset_hz, self.hi_offset_hz = -self.rate / 2, self.rate / 2
        self.passes = 0

    def _make(self, n: int) -> bytes:
        need, out = n * self.bps, []
        while need > 0:
            chunk = self.f.read(need)
            chunk = chunk[: len(chunk) // self.bps * self.bps]
            if not chunk:
                if not self.loop:
                    break
                self.f.seek(0)
                self.passes += 1
                continue
            out.append(chunk)
            need -= len(chunk)
        return convert(b"".join(out), self.fmt)

    def close(self) -> None:
        try:
            self.f.close()
        except OSError:
            pass


# ----------------------------------------------------------------------------------------------- capture replay
def replay_rate(in_rate: int) -> tuple[int, int]:
    """(TX sample rate, integer upsampling factor).  The HackRF needs 2 MS/s or more: slower captures are upsampled by the
    smallest integer factor that reaches 2 MS/s, so the centre frequency and the tone frequencies are untouched."""
    in_rate = int(in_rate)
    up = 1 if in_rate >= RATE_MIN else -(-RATE_MIN // in_rate)
    tx = in_rate * up
    if tx > RATE_MAX:
        raise ValueError(f"capture sample rate {in_rate} cannot be transmitted (maximum {RATE_MAX / 1e6:g} MS/s)")
    return tx, up


class ReplaySource(Source):
    """Plays a library capture (cs8 file + sidecar dict): once, ``repeats`` times or in a loop, with a gap between repeats and an
    amplitude factor.  Slower captures are resampled up with a polyphase filter (``scipy.signal.resample_poly``), block by block
    with a few samples of context on both sides so the block borders do not show."""

    BLOCK = 1 << 17
    CONTEXT = 32

    def __init__(self, path: str, meta: dict, repeats: int = 1, loop: bool = False, gap_s: float = 0.0, amplitude: float = 1.0,
                 duration_s: float | None = None) -> None:
        in_rate = int(meta["sample_rate"])
        tx, self.up = replay_rate(in_rate)
        super().__init__(rate=tx, duration_s=duration_s)
        self.path, self.in_rate, self.repeats, self.loop = str(path), in_rate, int(repeats), bool(loop)
        self.gap_samples = int(round(float(gap_s) * tx))
        self.amplitude = float(amplitude)
        try:
            self.total = Path(self.path).stat().st_size // 2
            self.f = open(self.path, "rb")
        except OSError as e:
            raise ValueError(f"cannot open capture: {e.strerror or e}") from None
        if self.total < 16:
            self.f.close()
            raise ValueError("capture is empty")
        occ = meta.get("occupied") or {}
        half = tx / 2
        self.lo_offset_hz = max(-half, float(occ.get("lo_hz", -in_rate / 2)))
        self.hi_offset_hz = min(half, float(occ.get("hi_hz", in_rate / 2)))
        if self.hi_offset_hz <= self.lo_offset_hz:
            self.lo_offset_hz, self.hi_offset_hz = -in_rate / 2, in_rate / 2
        self.passes = 0
        self._buf = b""
        self._gen = self._stream()

    def _read(self, start: int, count: int) -> np.ndarray:
        self.f.seek(2 * start)
        raw = self.f.read(2 * count)
        x = np.frombuffer(raw[: len(raw) // 2 * 2], np.int8).astype(np.float32) / 127.0
        return (x[0::2] + 1j * x[1::2]).astype(np.complex64)

    def _one_pass(self):
        from scipy.signal import resample_poly
        for s in range(0, self.total, self.BLOCK):
            e = min(self.total, s + self.BLOCK)
            s0, e0 = max(0, s - self.CONTEXT), min(self.total, e + self.CONTEXT)
            x = self._read(s0, e0 - s0) * self.amplitude
            y = resample_poly(x, self.up, 1).astype(np.complex64) if self.up > 1 else x
            a = (s - s0) * self.up
            yield to_int8(y[a: a + (e - s) * self.up], 0.0)

    def _stream(self):
        while self.loop or self.passes < self.repeats:
            if self.passes > 0 and self.gap_samples:
                left = self.gap_samples
                while left > 0:
                    k = min(left, 1 << 19)
                    yield bytes(2 * k)
                    left -= k
            yield from self._one_pass()
            self.passes += 1

    def _make(self, n: int) -> bytes:
        need = 2 * n
        while len(self._buf) < need:
            try:
                self._buf += next(self._gen)
            except StopIteration:
                break
        out, self._buf = self._buf[:need], self._buf[need:]
        if len(out) < need:
            self.remaining = 0
        return out

    def close(self) -> None:
        try:
            self.f.close()
        except OSError:
            pass
