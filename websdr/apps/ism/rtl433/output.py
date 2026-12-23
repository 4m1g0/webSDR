"""Event data helpers, the Python counterpart of rtl_433 ``data_make`` / ``data_*`` (include/data.h, src/data.c).

Ported from rtl_433 (GPL-2.0-or-later), Copyright (C) 2018 Christian W. Zuckschwerdt and the rtl_433 contributors.

An event is a plain ``dict`` (insertion ordered, exactly the key order rtl_433 prints in its JSON output):

* ``DATA_INT``     -> ``int`` (wrapped to a C ``int`` like rtl_433 does)
* ``DATA_DOUBLE``  -> ``float``
* ``DATA_STRING``  -> ``str``
* ``DATA_ARRAY``   -> ``list``
* ``DATA_DATA``    -> nested ``dict``

Print formats (``DATA_FORMAT``) and pretty keys are accepted and dropped: only the machine readable JSON content matters.
``to_json`` formats an event like ``rtl_433 -F json`` does (doubles with 3 decimals).

Porting a C ``data_make`` is mechanical::

    data = data_make(
        "model",         "",            DATA_STRING, "Nexus-T",
        "id",            "House Code",  DATA_INT,    id,
        "temperature_C", "Temperature", DATA_FORMAT, "%.2f C", DATA_DOUBLE, temp_c,
        "test",          "Test?",       DATA_COND,   testmode, DATA_INT,    int(bool(testmode)),
        None)                                   # the terminating NULL is optional
"""
from __future__ import annotations

import json
import math

from .constants import (DATA_ARRAY, DATA_COND, DATA_DATA, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING)

__all__ = ["data_make", "data_array", "data_int", "data_dbl", "data_str", "data_ary", "data_dat", "data_hex",
           "data_prepend", "to_json", "wrap_int"]


def wrap_int(v) -> int:
    """Convert to a C ``int`` (32 bit two's complement), as the ``DATA_INT`` varargs of rtl_433 do."""
    v = int(v) & 0xFFFFFFFF
    return v - 0x100000000 if v & 0x80000000 else v


def _convert(dtype: int, value):
    if dtype == DATA_INT:
        return wrap_int(value)
    if dtype == DATA_DOUBLE:
        return float(value)
    if dtype == DATA_STRING:
        return "" if value is None else str(value)
    if dtype in (DATA_ARRAY, DATA_DATA):
        return value
    raise ValueError("unknown data type %r" % (dtype,))


def data_array(dtype: int, values) -> list:
    """``data_array(n, type, values)``: an array value for ``DATA_ARRAY``; ``dtype`` is the element type
    (``DATA_INT``, ``DATA_DOUBLE``, ``DATA_STRING`` or ``DATA_DATA`` for a list of dicts)."""
    return [_convert(dtype, v) for v in values]


def data_make(*args) -> dict:
    """Construct an event like C ``data_make(key, pretty_key, type, value, ..., NULL)``.

    After ``key`` and ``pretty_key`` (any string, ignored) come the type modifiers ``DATA_FORMAT, "<fmt>"`` and/or
    ``DATA_COND, <condition>`` followed by the concrete type (``DATA_INT`` ...) and its value. An entry with a false
    condition is skipped. A ``None`` key (the C ``NULL`` terminator) or the end of the arguments ends the list.
    """
    out: dict = {}
    i = 0
    n = len(args)
    while i < n:
        key = args[i]
        if key is None:
            break
        i += 2  # key, pretty_key
        cond = True
        while True:
            if i >= n:
                raise ValueError("data_make: missing type/value after key %r" % (key,))
            t = args[i]
            if t == DATA_FORMAT:
                i += 2  # DATA_FORMAT, "<fmt>"
            elif t == DATA_COND:
                cond = cond and bool(args[i + 1])
                i += 2
            else:
                break
        dtype, value = args[i], args[i + 1]
        i += 2
        if cond:
            out[key] = _convert(dtype, value)
    return out


# -- type-safe appenders (``data_int`` etc.); ``first`` is the dict to extend or None to create a new one ----------------
def data_int(first, key, pretty_key, fmt, val) -> dict:
    first = {} if first is None else first
    first[key] = wrap_int(val)
    return first


def data_dbl(first, key, pretty_key, fmt, val) -> dict:
    first = {} if first is None else first
    first[key] = float(val)
    return first


def data_str(first, key, pretty_key, fmt, val) -> dict:
    first = {} if first is None else first
    first[key] = "" if val is None else str(val)
    return first


def data_ary(first, key, pretty_key, fmt, val) -> dict:
    first = {} if first is None else first
    first[key] = val
    return first


def data_dat(first, key, pretty_key, fmt, val) -> dict:
    first = {} if first is None else first
    first[key] = val
    return first


def data_hex(first, key, pretty_key, fmt, val, length=None) -> dict:
    """Append a hex string of ``val[:length]``; ``fmt`` is the per-byte printf format (default ``%02x``)."""
    fmt = fmt or "%02x"
    if length is None:
        length = len(val)
    first = {} if first is None else first
    first[key] = "".join(fmt % val[i] for i in range(length))
    return first


def data_prepend(tail: dict, head: dict) -> dict:
    """Prepend the entries of ``head`` to ``tail`` (``data_prepend``) and return the new dict."""
    out = dict(head)
    out.update(tail)
    return out


# -------------------------------------------------------------------------------------------------- JSON
def _fmt_value(v) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, int):
        return "%d" % v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return "null"
        return "%.3f" % v
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(_fmt_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return to_json(v)
    return json.dumps(v)


def to_json(event: dict) -> str:
    """Format an event like ``rtl_433 -F json`` (``"key" : value`` pairs, doubles with 3 decimals)."""
    return "{" + ", ".join("%s : %s" % (json.dumps(k), _fmt_value(v)) for k, v in event.items()) + "}"
