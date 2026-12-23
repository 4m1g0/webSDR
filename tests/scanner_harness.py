"""Helpers for the Scanner tests: a synthetic receiver that runs faster than real time and an engine rig."""
import threading
import time

from websdr.apps.scanner import channels as chmod
from websdr.apps.scanner.engine import ScanEngine, Unit
from websdr.apps.scanner.store import LogStore
from websdr.apps.scanner.stt import FakeTranscriber, SttService
from websdr.apps.scanner.synth import KeyedStation
from websdr.device import SyntheticDevice


class PacedDevice(SyntheticDevice):
    """Synthetic receiver paced at ``speed`` times real time (the scanner uses the sample clock, so a scenario of N device
    seconds takes N / speed real seconds)."""

    def __init__(self, stations=(), speed=4.0, noise=0.01, seed=1, latency=131072):
        super().__init__(realtime=False, stations=[], noise=noise, seed=seed, lo_drift_hz=0.0)
        self.speed = speed
        self.retune_latency_samples = latency
        self.name = f"Paced {seed}"
        for s in stations:
            self.extra_signals.append(lambda c, fs, idx, s=s: s.render(c, fs, idx))
        self._t0p = None

    def read(self, n):
        x = super().read(n)
        now = time.monotonic()
        if self._t0p is None:
            self._t0p = now - 0.0
            self._np = 0
        self._np += n
        due = self._t0p + self._np / float(self.sample_rate) / self.speed
        if due > now:
            time.sleep(due - now)
        return x

    def open(self, *a, **k):
        super().open(*a, **k)
        self._t0p = None


class Slot:
    def __init__(self, i):
        self.id = f"demo{i}"
        self.index = i


def station(freq, on=3.0, period=40.0, phase=2.0, mode="nfm", amp=0.02, seed=1, ctcss=None):
    return KeyedStation(freq, amp, mode, period, on, phase, ctcss, seed)


class Rig:
    def __init__(self, tmp_path, stations, cfg=None, n_dev=1, speed=4.0, script=None, factory=None):
        self.cfg = chmod.clean_config({"presets": {}, "ranges": [{"start_hz": 446006250, "stop_hz": 446093750, "step_hz": 12500, "mode": "nfm"}],
                                       "hang_s": 1.0, "min_tx_s": 0.5, "stt": {"backend": "fake", "model": "fake"}, **(cfg or {})})
        self.store = LogStore(tmp_path)
        self.tr = FakeTranscriber(script=script)
        self.stt = SttService(self.store, lambda: self.cfg, factory=factory or (lambda b, m, a: self.tr))
        self.stt.start()
        self.events = []
        self.eng = ScanEngine(self.cfg, self.store, self.stt, emit=self.events.append)
        self.units = []
        for i in range(n_dev):
            dev = PacedDevice(stations, speed=speed, seed=i + 1)
            dev.open(446.05e6, self.cfg["sample_rate"])
            u = Unit(Slot(i), dev, self.cfg["sample_rate"], i == 0)
            self.units.append(u)
            if i == 0:
                self.eng.set_primary(u)
            else:
                self.eng.add_extra(u)
        self.thread = threading.Thread(target=self.eng.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.eng.stop()
        self.thread.join(10)
        for t in self.eng.threads:
            t.join(10)
        for u in self.units:
            u.close()
        self.stt.wait_idle(5)
        self.stt.stop()
        self.store.close()

    def until(self, cond, timeout=30.0):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def rows(self):
        return self.store.query({}, limit=1000, order="asc")[0]

    def clock(self):
        return self.units[0].clock()
