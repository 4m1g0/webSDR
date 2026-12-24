"""Run decoders on pulse trains and on IQ samples (the ``run_ook_demods`` / ``run_fsk_demods`` / ``push_sdr_flow`` of
rtl_433, src/r_api.c and src/r_flow.c).

Ported from rtl_433 (GPL-2.0-or-later), Copyright (C) 2015 Tommy Vestermark and the rtl_433 contributors.

Public API::

    decode_pulses(pulse_data, devices=None, fsk=None, ...) -> list[dict]    # one pulse train (a "package")
    decode_iq(samples, sample_rate, freq=433.92e6, devices=None, ...) -> list[dict]   # IQ -> pulses -> events

Events are the dicts the decoders produce (``model``, ``id``, ... in rtl_433's key order) followed by the run metadata
that rtl_433 prints with ``-M level`` (``mod``, ``freq`` or ``freq1`` / ``freq2``, ``rssi``, ``snr``, ``noise``).
Like rtl_433, all devices of the lowest priority are run first; devices of a higher priority only run if no event was
produced for the package.
"""
from __future__ import annotations

from typing import Iterable, Optional

import numpy as np

from websdr import native

from . import baseband
from .constants import FSK_DEMOD_MIN_VAL
from .pulse_data import PulseData
from .pulse_detect import Demodulator, FSK_ORDER_AUTO, FSK_CLASSIC, FSK_MINMAX, FSK_HYSTERESIS, FSK_MEDIAN
from .pulse_slicer import SLICERS, Train
from .registry import Device, get_devices

__all__ = ["Runner", "decode_pulses", "decode_iq", "iq_to_cu8", "FSK_MODES"]

#: ``fsk_pulse_detect_mode`` names of rtl_433's ``-Y`` option
FSK_MODES = {
    "auto": FSK_ORDER_AUTO,
    "classic": (FSK_CLASSIC,),
    "minmax": (FSK_MINMAX,),
    "hysteresis": (FSK_HYSTERESIS,),
    "median": (FSK_MEDIAN,),
}


def _meta(pd: PulseData, fsk: bool) -> dict:
    """The ``-M level`` run metadata appended to every event (``data_acquired_handler`` of r_api.c)."""
    if fsk:
        return {"mod": "FSK", "freq1": pd.freq1_hz / 1e6, "freq2": pd.freq2_hz / 1e6, "rssi": pd.rssi_db,
                "snr": pd.snr_db, "noise": pd.noise_db}
    return {"mod": "ASK", "freq": pd.freq1_hz / 1e6, "rssi": pd.rssi_db, "snr": pd.snr_db, "noise": pd.noise_db}


class Runner:
    """Runs a list of devices on packages. Keep one instance per stream: devices keep their statistics in it."""

    def __init__(self, devices: Optional[Iterable[Device]] = None, report_meta: bool = True,
                 report_protocol: bool = False, report_time: bool = False) -> None:
        self.devices = list(devices) if devices is not None else get_devices()
        self.report_meta = report_meta
        self.report_protocol = report_protocol
        self.report_time = report_time
        self.events: list[dict] = []
        self.priorities = sorted({d.priority for d in self.devices})

    # -- one package ------------------------------------------------------------------------------------------------
    def run_package(self, pd: PulseData, fsk: bool) -> int:
        """``run_ook_demods`` / ``run_fsk_demods``: slice ``pd`` for every matching device, lowest priority first,
        stop at the first priority that produced a message. Returns the number of decoded messages."""
        pd.train = Train(pd) if native.get("ism") else None
        try:
            return self._run_package(pd, fsk)
        finally:
            pd.train = None

    def _run_package(self, pd: PulseData, fsk: bool) -> int:
        p_events = 0
        for priority in self.priorities:
            if p_events:
                break
            for dev in self.devices:
                if dev.priority != priority:
                    continue
                if (dev.modulation >= FSK_DEMOD_MIN_VAL) != fsk:
                    continue
                slicer = SLICERS.get(dev.modulation)
                if slicer is None:
                    continue
                p_events += slicer(pd, dev)
                if dev.events:
                    self._collect(dev, pd, fsk)
        return p_events

    def _collect(self, dev: Device, pd: PulseData, fsk: bool) -> None:
        for ev in dev.events:
            out = dict(ev)
            if self.report_protocol and dev.protocol_num:
                out = {"protocol": dev.protocol_num, **out}
            if self.report_time:
                out = {"time": "@%.6fs" % (pd.offset / pd.sample_rate), **out}
            if self.report_meta:
                out.update(_meta(pd, fsk))
            self.events.append(out)
        dev.events.clear()

    # -- demodulator handler interface ---------------------------------------------------------------------------------
    def ook(self, pd: PulseData) -> int:
        return self.run_package(pd, False)

    def fsk(self, candidates: list) -> int:
        n = 0
        for pd in candidates:
            n += self.run_package(pd, True)
            if n:
                break
        return n

    def take_events(self) -> list[dict]:
        out, self.events = self.events, []
        return out


def decode_pulses(pulse_data: PulseData, devices: Optional[Iterable[Device]] = None, fsk: Optional[bool] = None,
                  **runner_kw) -> list[dict]:
    """Decode one pulse train. ``fsk`` forces the OOK / FSK device class (default: FSK if ``fsk_f2_est`` or
    ``freq2_hz`` is set). Returns the list of events."""
    runner = Runner(devices, **runner_kw)
    if fsk is None:
        fsk = bool(pulse_data.fsk_f2_est or pulse_data.freq2_hz)
    runner.run_package(pulse_data, fsk)
    return runner.take_events()


def iq_to_cu8(samples) -> np.ndarray:
    """Convert IQ samples to the ``(n, 2)`` uint8 layout of rtl_433's CU8: ``bytes`` / uint8 arrays are interleaved
    I, Q bytes; complex arrays are scaled with full scale 1.0 -> +-127.5."""
    a = samples
    if isinstance(a, (bytes, bytearray, memoryview)):
        a = np.frombuffer(a, dtype=np.uint8)
    a = np.asarray(a)
    if np.iscomplexobj(a):
        a = np.stack([a.real, a.imag], axis=1)
        return np.clip(np.floor(a * 127.5 + 128.0), 0, 255).astype(np.uint8)
    if a.dtype == np.uint8:
        if a.ndim == 1:
            return a[: len(a) // 2 * 2].reshape(-1, 2)
        return a
    raise TypeError("samples must be CU8 bytes/uint8 or a complex array")


def decode_iq(samples, sample_rate: int, freq: float = 433.92e6, devices: Optional[Iterable[Device]] = None,
              fsk_mode: str = "auto", use_mag_est: bool = False, fast: bool = True, exact_filters: bool = False,
              min_level_db: float = -12.1442, min_snr_db: float = 9.0, **runner_kw) -> list[dict]:
    """Decode IQ samples: envelope + FM demodulation -> pulse detection (OOK and FSK) -> slicers -> decoders.

    ``samples``: CU8 ``bytes`` / uint8 array (interleaved I, Q) or a complex array. ``freq`` is the centre frequency
    in Hz (reported as ``freq`` / ``freq1`` / ``freq2``). ``fsk_mode``: ``auto`` (all four FSK detectors, rtl_433's
    default), ``classic``, ``minmax``, ``hysteresis`` or ``median``. ``fast=False`` disables the idle-block skipping
    of the pulse detector, ``exact_filters=True`` the bit-exact (slow) integer IIR filters.
    """
    iq = iq_to_cu8(samples)
    if len(iq) == 0:
        return []
    runner = Runner(devices, **runner_kw)
    need_fm = any(d.modulation >= FSK_DEMOD_MIN_VAL for d in runner.devices)
    env = baseband.envelope_mag_cu8(iq) if use_mag_est else baseband.envelope_amp_cu8(iq)
    am = baseband.lowpass_am(env, exact=exact_filters)
    fm = baseband.demod_fm_cu8(iq, int(sample_rate), 0.1, exact=exact_filters) if need_fm else None
    demod = Demodulator(FSK_MODES[fsk_mode] if need_fm else (), use_mag_est=use_mag_est, fast=fast,
                        min_high_level_db=min_level_db, high_low_ratio_db=min_snr_db)
    demod.run(am, fm, int(sample_rate), float(freq), runner)
    return runner.take_events()
