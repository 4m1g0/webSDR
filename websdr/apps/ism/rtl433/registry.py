"""Device registry: the Python counterpart of rtl_433's ``r_device`` structs and the ``DEVICES`` list.

Ported from rtl_433 (GPL-2.0-or-later): include/r_device.h, include/decoder_util.h, src/decoder_util.c,
src/r_api.c (protocol numbering, priorities). Copyright (C) 2015 Tommy Vestermark, (C) 2018 Christian Zuckschwerdt.

A decoder is a function ``fn(decoder, bitbuffer)`` registered with the ``@device`` decorator::

    @device(key="nexus", name="Nexus, FreeTec NC-7345 ...", modulation=OOK_PULSE_PPM,
            short_width=1000, long_width=2000, gap_limit=3000, reset_limit=5000, priority=10,
            fields=["model", "id", "channel", "battery_ok", "temperature_C", "humidity", "test"])
    def nexus_decode(decoder, bitbuffer):
        ...
        decoder.output_data(data_make(...))   # emit an event (call it as often as C calls decoder_output_data)
        return 1                              # number of decoded messages, or a DECODE_* negative code

The function may also *return a list of event dicts* instead of calling ``output_data`` (the count is the list length),
or return an ``int``: ``n > 0`` messages decoded, ``DECODE_ABORT_LENGTH`` / ``DECODE_ABORT_EARLY`` / ``DECODE_FAIL_MIC`` /
``DECODE_FAIL_SANITY`` (or 0) for "not this device / malformed".

The decorator can be stacked on one function when a C file declares several ``r_device`` structs that share a decoder.
``key`` is the C variable name of the ``r_device`` (``nexus``, ``nexus_sauna``, ``fineoffset_WH2`` ...): it selects the
protocol number (the position in ``DEVICES`` of rtl_433, see ``protocols.py``) and thus the run order and ``-R`` number.

Decoders must be pure functions of the bitbuffer: no I/O, no global mutable state (per-device state lives in
``decoder.decode_ctx``, a per-run dict).
"""
from __future__ import annotations

import importlib
import logging
import pkgutil
from dataclasses import dataclass, field
from typing import Callable, Optional

from .constants import (DECODE_FAIL_SANITY, FSK_DEMOD_MIN_VAL, MODULATION_NAMES)
from .protocols import PROTOCOL_NUM

__all__ = ["Device", "device", "register_device", "discover", "get_devices", "all_templates", "decoder_create",
           "STRICT"]

log = logging.getLogger("websdr.rtl433")

#: If True a decoder returning an invalid code raises (the C code exits); tests switch this on.
STRICT = False

_TEMPLATES: dict[str, "Device"] = {}


@dataclass
class Device:
    """One decoder (``r_device``). Timings are in microseconds. Instances returned by ``get_devices`` are private copies
    with their own statistics, ``decode_ctx`` and event queue."""

    name: str
    modulation: int
    decode_fn: Optional[Callable] = None
    short_width: float = 0.0   #: short symbol nominal width [us]
    long_width: float = 0.0    #: long symbol nominal width [us]
    reset_limit: float = 0.0   #: maximum gap length to end a transmission (bitbuffer) [us]
    gap_limit: float = 0.0     #: maximum gap length to end a packet (bit row) [us]
    sync_width: float = 0.0    #: sync symbol nominal width [us]
    tolerance: float = 0.0     #: maximum allowed deviation from nominal symbol widths [us]
    priority: int = 0          #: run later and only if no previous event was produced
    disabled: int = 0          #: 0 default enabled, 1 default disabled, 2 disabled, 3 disabled and hidden
    fields: tuple = ()         #: output field names (CSV header)
    key: str = ""              #: C ``r_device`` variable name
    protocol_num: int = 0      #: rtl_433 protocol number (1-based position in DEVICES)
    module: str = ""           #: python module that defines it
    create_fn: Optional[Callable] = None   #: ``create_fn(args: str) -> Device`` (flex decoder)
    verbose: int = 0
    verbose_bits: int = 0
    decode_ctx: object = None  #: free per-run state for the decoder (``decoder_user_data``)
    events: list = field(default_factory=list)   #: events output since the runner last collected them
    decode_events: int = 0
    decode_ok: int = 0
    decode_messages: int = 0
    decode_fails: list = field(default_factory=lambda: [0] * 5)

    # --- decoder API ---------------------------------------------------------------------------------------------
    def output_data(self, data: dict) -> None:
        """``decoder_output_data``: emit one event (a dict made with ``data_make``)."""
        self.events.append(data)

    def log(self, level: int, func: str, msg: str) -> None:
        """``decoder_log``: terse debug message, shown when ``verbose >= level``."""
        if self.verbose >= level:
            log.warning("%s: %s: %s", self.name, func, msg)

    def logf(self, level: int, func: str, fmt: str, *args) -> None:
        """``decoder_logf``: like ``log`` with a printf-style format."""
        if self.verbose >= level:
            log.warning("%s: %s: %s", self.name, func, fmt % args if args else fmt)

    def log_bitbuffer(self, level: int, func: str, bitbuffer, msg: str = "") -> None:
        """``decoder_log_bitbuffer``."""
        if self.verbose >= level:
            log.warning("%s: %s: %s %s", self.name, func, msg, bitbuffer.codes())

    def log_bitrow(self, level: int, func: str, bitrow, bit_len: int, msg: str = "") -> None:
        """``decoder_log_bitrow``."""
        if self.verbose >= level:
            from .bitbuffer import bitrow_code
            log.warning("%s: %s: %s %s", self.name, func, msg, bitrow_code(bitrow, bit_len))

    # --- housekeeping ----------------------------------------------------------------------------------------------
    @property
    def is_fsk(self) -> bool:
        return self.modulation >= FSK_DEMOD_MIN_VAL

    @property
    def modulation_name(self) -> str:
        return MODULATION_NAMES.get(self.modulation, str(self.modulation))

    def clone(self, **overrides) -> "Device":
        """``decoder_create(template)``: a fresh private copy (statistics, queue and ``decode_ctx`` reset)."""
        d = Device(**{f: getattr(self, f) for f in _CONFIG_FIELDS})
        d.decode_ctx = {}
        for k, v in overrides.items():
            setattr(d, k, v)
        return d

    def account(self, bitbuffer) -> int:
        """Run the decoder on a bitbuffer and do the statistics accounting of ``account_event`` (pulse_slicer.c).

        Returns the number of decoded messages (>0) or 0. Emitted events are appended to ``self.events``."""
        ret = 0
        if self.decode_fn is not None:
            n_before = len(self.events)
            ret = self.decode_fn(self, bitbuffer)
            if isinstance(ret, (list, tuple)):
                self.events.extend(ret)
                ret = len(ret)
            elif ret is None:
                ret = 0
            elif isinstance(ret, dict):
                self.events.append(ret)
                ret = 1
            elif ret > 0 and len(self.events) == n_before and STRICT:
                raise RuntimeError("decoder %r returned %d but emitted no event" % (self.key, ret))
        self.decode_events += 1
        if ret > 0:
            self.decode_ok += 1
            self.decode_messages += ret
        elif ret >= DECODE_FAIL_SANITY:
            self.decode_fails[-ret] += 1
            ret = 0
        else:
            msg = "Decoder %r gave invalid return value %d: notify maintainer" % (self.key, ret)
            if STRICT:
                raise RuntimeError(msg)
            log.error(msg)
            ret = 0
        return ret


_CONFIG_FIELDS = ("name", "modulation", "decode_fn", "short_width", "long_width", "reset_limit", "gap_limit",
                  "sync_width", "tolerance", "priority", "disabled", "fields", "key", "protocol_num", "module",
                  "create_fn", "verbose", "verbose_bits")


def decoder_create(template: Optional[Device] = None, **overrides) -> Device:
    """``decoder_create``: a new device, copied from ``template`` when given (used by ``create_fn`` factories)."""
    if template is None:
        return Device(name=overrides.pop("name", ""), modulation=overrides.pop("modulation", 0), decode_ctx={},
                      **overrides)
    return template.clone(**overrides)


def register_device(dev: Device) -> Device:
    """Register a ready made template device (used by the ``@device`` decorator)."""
    if not dev.key:
        raise ValueError("device %r needs a key" % dev.name)
    if dev.key in _TEMPLATES:
        raise ValueError("duplicate device key %r" % dev.key)
    dev.protocol_num = PROTOCOL_NUM.get(dev.key, 0)
    _TEMPLATES[dev.key] = dev
    return dev


def device(*, name: str, modulation: int, key: Optional[str] = None, short_width: float = 0.0,
           long_width: float = 0.0, reset_limit: float = 0.0, gap_limit: float = 0.0, sync_width: float = 0.0,
           tolerance: float = 0.0, priority: int = 0, disabled: int = 0, fields=(), create_fn=None):
    """Decorator: register ``fn(decoder, bitbuffer)`` as a device (one ``r_device`` struct of C).

    ``key`` is the C variable name of the ``r_device`` (default: the function name). All timings are in microseconds.
    Stack the decorator to register several devices with the same decode function.
    """

    def deco(fn):
        register_device(Device(name=name, modulation=modulation, decode_fn=fn, short_width=short_width,
                               long_width=long_width, reset_limit=reset_limit, gap_limit=gap_limit,
                               sync_width=sync_width, tolerance=tolerance, priority=priority, disabled=disabled,
                               fields=tuple(fields), key=key or fn.__name__, module=fn.__module__,
                               create_fn=create_fn))
        return fn

    return deco


_discovered = False


def discover() -> None:
    """Import every module of ``websdr.apps.ism.rtl433.devices`` so that their ``@device`` decorators run."""
    global _discovered
    if _discovered:
        return
    from . import devices as pkg
    for m in pkgutil.iter_modules(pkg.__path__):
        if m.name.startswith("_"):
            continue
        importlib.import_module("%s.%s" % (pkg.__name__, m.name))
    _discovered = True


def all_templates() -> list[Device]:
    """All registered template devices in protocol-number order (unnumbered ones last, in registration order)."""
    discover()
    return sorted(_TEMPLATES.values(), key=lambda d: (d.protocol_num == 0, d.protocol_num))


def get_devices(keys=None, protocols=None, disabled: int = 0) -> list[Device]:
    """Fresh private device instances ready to run, in rtl_433 order.

    ``keys`` / ``protocols``: only these keys (C variable names) / protocol numbers (explicitly selected devices are
    included even if disabled by default). Otherwise every device with ``disabled <= disabled`` is returned
    (default 0 = the set rtl_433 enables without ``-R``).
    """
    out = []
    keys = set(keys) if keys is not None else None
    protocols = set(protocols) if protocols is not None else None
    for t in all_templates():
        if keys is not None or protocols is not None:
            if not ((keys and t.key in keys) or (protocols and t.protocol_num in protocols)):
                continue
        elif t.disabled > disabled:
            continue
        out.append(t.clone())
    return out
