"""Flexible general purpose decoder (``-X`` spec strings).

Ported from rtl_433 src/devices/flex.c (GPL-2.0-or-later), Copyright (C) 2017 Christian Zuckschwerdt.

Usage::

    from websdr.apps.ism.rtl433.devices.flex import flex_create_device
    dev = flex_create_device("n=doorbell,m=OOK_PWM,s=400,l=800,r=7000,g=1000,match={24}0xa9878c,repeats>=3")
    events = decode_pulses(pulse_data, devices=[dev])       # or decode_iq(..., devices=[dev])

``<spec>`` is ``key=value[,key=value...]`` exactly as documented by ``rtl_433 -X help`` (see ``HELP``). Errors raise
``ValueError`` instead of terminating the process. The registered template ``flex_decoder`` carries ``create_fn``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..bit_util import (extract_bits_symbols, extract_bytes_uart_8n1, extract_bytes_uart_8n2,
                        extract_bytes_uart_8o1, reflect_bytes)
from ..bitbuffer import BitBuffer
from ..constants import (BITBUF_ROWS, DATA_ARRAY, DATA_DATA, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_ABORT_LENGTH, DECODE_FAIL_SANITY, FSK_PULSE_MANCHESTER_ZEROBIT, FSK_PULSE_PCM,
                         FSK_PULSE_PWM, OOK_PULSE_DMC, OOK_PULSE_MANCHESTER_ZEROBIT, OOK_PULSE_PCM, OOK_PULSE_PIWM_DC,
                         OOK_PULSE_PIWM_RAW, OOK_PULSE_PPM, OOK_PULSE_PWM, OOK_PULSE_PWM_OSV1, OOK_PULSE_RZ)
from ..output import data_make
from ..registry import Device, device, decoder_create

UART_MODE_8N1, UART_MODE_8N2, UART_MODE_8O1 = 1, 2, 3
FLEX_GET_STR_LEN = 32
FLEX_DEV_NAME_LEN = 64
GETTER_MAP_SLOTS = 16
GETTER_SLOTS = 12

HELP = """\t\t= Flex decoder spec =
Use -X <spec> to add a flexible general purpose decoder.

<spec> is "key=value[,key=value...]"
Common keys are:
\tname=<name> (or: n=<name>)  modulation=<modulation> (or: m=<modulation>)
\tshort=<short> (or: s)  long=<long> (or: l)  sync=<sync> (or: y)  reset=<reset> (or: r)  gap=<gap> (or: g)
\ttolerance=<tolerance> (or: t)  priority=<n> : run decoder only as fallback
<modulation> is one of: OOK_MC_ZEROBIT OOK_PCM OOK_RZ OOK_PPM OOK_PWM OOK_DMC OOK_PIWM_RAW OOK_PIWM_DC OOK_MC_OSV1
                        FSK_PCM FSK_PWM FSK_MC_ZEROBIT
Available options are:
\tbits=<n> rows=<n> repeats=<n> (also bits>=n, bits<=n ...)  invert  reflect  decode_uart=<8n1|8n2|8o1>
\tdecode_dm  decode_mc  match=<bits>  preamble=<bits>  unique  countonly
\tsymbol_zero=<bits> symbol_one=<bits> symbol_sync=<bits>  get=<name>:@<offset>:<mask>[:[map]][:%<fmt>]
E.g. -X "n=doorbell,m=OOK_PWM,s=400,l=800,r=7000,g=1000,match={24}0xa9878c,repeats>=3"
"""

_MODULATIONS = {
    "OOK_MC_ZEROBIT": OOK_PULSE_MANCHESTER_ZEROBIT, "OOK_PCM": OOK_PULSE_PCM, "OOK_RZ": OOK_PULSE_RZ,
    "OOK_PPM": OOK_PULSE_PPM, "OOK_PWM": OOK_PULSE_PWM, "OOK_DMC": OOK_PULSE_DMC,
    "OOK_PIWM_RAW": OOK_PULSE_PIWM_RAW, "OOK_PIWM_DC": OOK_PULSE_PIWM_DC, "OOK_MC_OSV1": OOK_PULSE_PWM_OSV1,
    "FSK_PCM": FSK_PULSE_PCM, "FSK_PWM": FSK_PULSE_PWM, "FSK_MC_ZEROBIT": FSK_PULSE_MANCHESTER_ZEROBIT,
}


def _bit(data, b: int) -> int:
    return (data[b >> 3] >> (7 - (b & 7))) & 1


def compact_number(data, bit_offset: int, mask: int) -> int:
    """Extract all mask bits skipping unmasked bits of a number up to 32/64 bits."""
    top_bit = 0
    while mask >> top_bit:
        top_bit += 1
    val = 0
    for b in range(top_bit - 1, -1, -1):
        if mask & (1 << b):
            val = (val << 1) | _bit(data, bit_offset)
        bit_offset += 1
    return val


def extract_number(data, bit_offset: int, bit_count: int) -> int:
    """Extract a number up to 32/64 bits from the given offset with the given bit length."""
    pos = bit_offset // 8  # the first byte we need
    shl = bit_offset - pos * 8  # shift left we need to align
    length = (shl + bit_count + 7) // 8  # number of bytes we need
    shr = 8 * length - shl - bit_count  # actual shift right
    val = data[pos]
    val = ((val << shl) & 0xFF) >> shl  # mask off top bits
    for i in range(1, length - 1):
        val = (val << 8) | data[pos + i]
    # shift down and add the last bits, so we don't potentially loose the top bits
    if length > 1:
        val = (val << (8 - shr)) | (data[pos + length - 1] >> shr)
    else:
        val >>= shr
    return val & 0xFFFFFFFFFFFFFFFF


@dataclass
class FlexGet:
    bit_offset: int = 0
    bit_count: int = 0
    mask: int = 0
    name: str = ""
    map: list = field(default_factory=list)   # [(key, value)]
    format: str = ""


@dataclass
class FlexParams:
    name: str = ""
    dev_name: str = ""
    min_rows: int = 0
    max_rows: int = 0
    min_bits: int = 0
    max_bits: int = 0
    min_repeats: int = 0
    max_repeats: int = 0
    invert: int = 0
    reflect: int = 0
    unique: int = 0
    count_only: int = 0
    match_len: int = 0
    match_bits: bytes = b""
    preamble_len: int = 0
    preamble_bits: bytes = b""
    symbol_zero: int = 0
    symbol_one: int = 0
    symbol_sync: int = 0
    getter: list = field(default_factory=list)
    decode_uart: int = 0
    decode_dm: int = 0
    decode_mc: int = 0


def print_row_bytes(bits, num_bits: int) -> str:
    s = "".join("%02x" % bits[col] for col in range((num_bits + 7) // 8))
    return s[: (2 * (num_bits + 3)) // 8]  # remove last nibble if needed


def render_getters(data: dict, bits, params: FlexParams) -> None:
    """Add a data line for each getter."""
    for getter in params.getter:
        if getter.bit_count <= 0:
            break
        if getter.mask:
            val = compact_number(bits, getter.bit_offset, getter.mask)
        else:
            val = extract_number(bits, getter.bit_offset, getter.bit_count)
        for key, sval in getter.map:
            if key == val:
                data[getter.name] = sval
                break
        else:
            v = val & 0xFFFFFFFF
            data[getter.name] = v - 0x100000000 if v & 0x80000000 else v   # C: data_int(..., (int) val)


def flex_callback(decoder, bitbuffer):
    """Generic flex decoder."""
    params: FlexParams = decoder.decode_ctx
    match_count = 0

    # discard short / unwanted bitbuffers
    if bitbuffer.num_rows < params.min_rows or (params.max_rows and bitbuffer.num_rows > params.max_rows):
        return DECODE_ABORT_LENGTH
    for i in range(bitbuffer.num_rows):
        if bitbuffer.bits_per_row[i] >= params.min_bits and (
                not params.max_bits or bitbuffer.bits_per_row[i] <= params.max_bits):
            match_count += 1
    if not match_count:
        return DECODE_ABORT_LENGTH

    # discard unless min_repeats, min_bits
    r = bitbuffer.find_repeated_row(params.min_repeats, params.min_bits)
    if r < 0:
        return DECODE_ABORT_EARLY

    if params.invert:
        bitbuffer.invert()

    if params.reflect:
        for i in range(bitbuffer.num_rows):
            reflect_bytes(bitbuffer.bb[i], (bitbuffer.bits_per_row[i] + 7) // 8)

    # discard unless match
    if params.match_len:
        r = -1
        match_count = 0
        for i in range(bitbuffer.num_rows):
            if bitbuffer.search(i, 0, params.match_bits, params.match_len) < bitbuffer.bits_per_row[i]:
                if r < 0:
                    r = i
                match_count += 1
        if not match_count:
            return DECODE_FAIL_SANITY

    # discard unless match, this should be an AND condition
    if params.preamble_len:
        r = -1
        match_count = 0
        for i in range(bitbuffer.num_rows):
            pos = bitbuffer.search(i, 0, params.preamble_bits, params.preamble_len)
            if pos < bitbuffer.bits_per_row[i]:
                if r < 0:
                    r = i
                match_count += 1
                pos += params.preamble_len
                length = bitbuffer.bits_per_row[i] - pos
                tmp = BitBuffer()
                bitbuffer.extract_bytes(i, pos, tmp.bb[0], length)
                nbytes = (length + 7) // 8
                bitbuffer.bb[i][:nbytes] = bytes(tmp.bb[0][:nbytes])
                bitbuffer.bits_per_row[i] = length
        if not match_count:
            return DECODE_FAIL_SANITY

    if params.symbol_zero:
        zero, one, sync = params.symbol_zero, params.symbol_one, params.symbol_sync
        for i in range(bitbuffer.num_rows):
            length = bitbuffer.bits_per_row[i]
            tmp = BitBuffer()
            length = extract_bits_symbols(bitbuffer.bb[i], 0, length, zero, one, sync, tmp.bb[0])
            nbytes = (length + 7) // 8
            bitbuffer.bb[i][:nbytes] = bytes(tmp.bb[0][:nbytes])  # safe to write over: can only be shorter
            bitbuffer.bits_per_row[i] = length

    if params.decode_uart:
        fn = {UART_MODE_8N1: extract_bytes_uart_8n1, UART_MODE_8N2: extract_bytes_uart_8n2,
              UART_MODE_8O1: extract_bytes_uart_8o1}[params.decode_uart]
        for i in range(bitbuffer.num_rows):
            length = bitbuffer.bits_per_row[i]
            tmp = BitBuffer()
            length = fn(bitbuffer.bb[i], 0, length, tmp.bb[0])
            bitbuffer.bb[i][:length] = bytes(tmp.bb[0][:length])
            bitbuffer.bits_per_row[i] = length * 8

    if params.decode_dm:
        for i in range(bitbuffer.num_rows):
            length = bitbuffer.bits_per_row[i]
            tmp = BitBuffer()
            bitbuffer.differential_manchester_decode(i, 0, tmp, length)
            length = tmp.bits_per_row[0]
            nbytes = (length + 7) // 8
            bitbuffer.bb[i][:nbytes] = bytes(tmp.bb[0][:nbytes])
            bitbuffer.bits_per_row[i] = length

    # IEEE 802.3 MC, may need G.E.Thomas option (bitbuffer_invert_row())
    if params.decode_mc:
        for i in range(bitbuffer.num_rows):
            length = bitbuffer.bits_per_row[i]
            tmp = BitBuffer()
            bitbuffer.manchester_decode(i, 0, tmp, length)
            length = tmp.bits_per_row[0]
            nbytes = (length + 7) // 8
            bitbuffer.bb[i][:nbytes] = bytes(tmp.bb[0][:nbytes])
            bitbuffer.bits_per_row[i] = length

    decoder.log_bitbuffer(1, params.name, bitbuffer, "")

    # discard duplicates
    if params.unique:
        row_bytes = print_row_bytes(bitbuffer.bb[r], bitbuffer.bits_per_row[r])
        data = data_make(
            "model", "", DATA_STRING, params.name,
            "count", "", DATA_INT, match_count,
            "num_rows", "", DATA_INT, bitbuffer.num_rows,
            "len", "", DATA_INT, bitbuffer.bits_per_row[r],
            "data", "", DATA_STRING, row_bytes)
        render_getters(data, bitbuffer.bb[r], params)  # add a data line for each getter
        decoder.output_data(data)
        return 1

    if params.count_only:
        decoder.output_data(data_make("model", "", DATA_STRING, params.name, "count", "", DATA_INT, match_count))
        return 1

    row_data = []
    row_codes = []
    for i in range(bitbuffer.num_rows):
        row_bytes = print_row_bytes(bitbuffer.bb[i], bitbuffer.bits_per_row[i])
        data = data_make("len", "", DATA_INT, bitbuffer.bits_per_row[i], "data", "", DATA_STRING, row_bytes)
        render_getters(data, bitbuffer.bb[i], params)
        row_data.append(data)
        if row_bytes == "":  # print at least one '0'
            row_bytes = "0"
        row_codes.append("{%d}%s" % (bitbuffer.bits_per_row[i], row_bytes))

    decoder.output_data(data_make(
        "model", "", DATA_STRING, params.name,
        "count", "", DATA_INT, match_count,
        "num_rows", "", DATA_INT, bitbuffer.num_rows,
        "rows", "", DATA_ARRAY, row_data,
        "codes", "", DATA_ARRAY, row_codes))
    return 1


OUTPUT_FIELDS = ("model", "count", "num_rows", "rows", "codes")


# ------------------------------------------------------------------------------------------------ spec parsing
def _fail(msg: str):
    raise ValueError("Bad flex spec, " + msg)


def _atoiv(s, default: int, hint: str) -> int:
    if not s:
        return default
    m = re.match(r"\s*[+-]?\d+", s)
    if not m:
        raise ValueError("%sinvalid number argument (%s)" % (hint, s))
    return int(m.group(0))


def _parse_float(s, hint: str) -> float:
    if s is None:
        raise ValueError("%smissing number argument" % hint)
    if not s:
        raise ValueError("%sempty number argument" % hint)
    try:
        return float(s)
    except ValueError:
        raise ValueError("%sinvalid number argument (%s)" % (hint, s)) from None


def _parse_modulation(s) -> int:
    if s is None:
        _fail("missing modulation!")
    try:
        return _MODULATIONS[s.upper()]
    except KeyError:
        _fail("unknown modulation!")


def _parse_bits(code):
    """Used for match, preamble, getter: exactly one bit row up to 1024 bits."""
    bits = BitBuffer()
    if code:
        bits.parse(code)
    if bits.num_rows != 1:
        _fail("\"match\", \"preamble\", and getter mask need exactly one bit row (%d found)!" % bits.num_rows)
    n = bits.bits_per_row[0]
    if n > 1024:
        _fail("\"match\", \"preamble\", and getter mask may have up to 1024 bits (%u found)!" % n)
    return n, bytes(bits.bb[0][:(n + 7) // 8])


def _parse_symbol(code) -> int:
    """Used for symbol decode, limited to 27 bits (32 - 5)."""
    bits = BitBuffer()
    if code:
        bits.parse(code)
    if bits.num_rows != 1:
        _fail("\"symbol\" needs exactly one bit row (%d found)!" % bits.num_rows)
    n = bits.bits_per_row[0]
    if n > 27:
        _fail("\"symbol\" may have up to 27 bits (%u found)!" % n)
    b = bits.bb[0]
    return ((b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]) | n


def _strtol(s: str, i: int):
    """C ``strtol(s + i, &end, 0)``: returns (value, new index)."""
    m = re.compile(r"[+-]?(0[xX][0-9a-fA-F]+|[0-9]+)").match(s, i)
    if not m:
        return 0, i
    text = m.group(0)
    digits = text.lstrip("+-")
    base = 16 if digits[:2].lower() == "0x" else (8 if digits[0] == "0" and len(digits) > 1 else 10)
    try:
        return int(text, base), m.end()
    except ValueError:  # e.g. "089": strtol stops at the first invalid octal digit
        m2 = re.compile(r"[+-]?0[0-7]*").match(s, i)
        return int(m2.group(0), 8), m2.end()


def _parse_map(arg: str, pos: int, getter: FlexGet) -> int:
    c = pos
    n = len(arg)
    while c < n and arg[c] == " ":
        c += 1
    if c < n and arg[c] == "[":
        c += 1
    while c < n:
        while c < n and arg[c] == " ":
            c += 1
        if c < n and arg[c] == "]":
            return c + 1
        if c >= n:
            break
        if len(getter.map) >= GETTER_MAP_SLOTS:
            _fail("\"get\" map has more than %d entries!" % GETTER_MAP_SLOTS)
        key, c = _strtol(arg, c)  # hex, oct, or dec
        while c < n and arg[c] == " ":
            c += 1
        if c < n and arg[c] == ":":
            c += 1
        while c < n and arg[c] == " ":
            c += 1
        e = c
        while e < n and arg[e] not in " ]":
            e += 1
        getter.map.append((key, arg[c:e][:FLEX_GET_STR_LEN - 1]))
        c = e
    return c


def _parse_getter(arg: str) -> FlexGet:
    getter = FlexGet()
    pos = 0
    n = len(arg)
    while pos < n:
        if arg[pos] == "[":
            pos = _parse_map(arg, pos, getter)
            continue
        end = arg.find(":", pos)
        token = arg[pos:end] if end >= 0 else arg[pos:]
        pos = end + 1 if end >= 0 else n
        if token.startswith("@"):
            getter.bit_offset = _strtol(token, 1)[0]
        elif token.startswith("{") or token[:1].isdigit():
            getter.bit_count, bitrow = _parse_bits(token)
            getter.mask = extract_number(bitrow + b"\0" * 8, 0, getter.bit_count)
        elif token.startswith("%"):
            getter.format = token[:FLEX_GET_STR_LEN - 1]
        else:
            getter.name = token[:FLEX_GET_STR_LEN - 1]
    if not getter.name:
        _fail("\"get\" missing name!")
    return getter


def _parse_uart_mode(s) -> int:
    if s is None:
        _fail("missing uart mode!")
    try:
        return {"8n1": UART_MODE_8N1, "8n2": UART_MODE_8N2, "8o1": UART_MODE_8O1}[s.lower()]
    except KeyError:
        _fail("unknown uart mode!")


def getkwargs(spec: str):
    """Split ``key=value,key=value`` like rtl_433's ``getkwargs``: yields (key, value or None)."""
    for piece in spec.split(","):
        k, sep, v = piece.partition("=")
        yield k, (v if sep else None)


def flex_create_device(spec: str) -> Device:
    """Build a flex decoder ``Device`` from a spec string (the ``create_fn`` of ``flex_decoder``)."""
    if not spec or spec[0] == "?" or "help".startswith(spec.lower()):
        raise ValueError(HELP)
    dev = decoder_create(None, name="General purpose decoder", modulation=0)
    params = FlexParams()
    dev.decode_ctx = params
    dev.create_fn = flex_create_device
    dev.decode_fn = flex_callback
    dev.key = "flex"
    dev.fields = OUTPUT_FIELDS

    for key, val in getkwargs(spec):
        key = "".join(key.split())  # remove_ws
        if val is not None:
            val = val.strip(" \t\r\n")  # trim_ws
        if not key:
            continue
        k = key.lower()
        if k in ("n", "name"):
            if val is None:
                _fail("missing name!")
            params.name = val[:FLEX_GET_STR_LEN - 1]
            params.dev_name = ("General purpose decoder '%s'" % val)[:FLEX_DEV_NAME_LEN - 1]
            dev.name = params.dev_name
        elif k in ("m", "modulation"):
            dev.modulation = _parse_modulation(val)
        elif k in ("s", "short"):
            dev.short_width = _parse_float(val, "short: ")
        elif k in ("l", "long"):
            dev.long_width = _parse_float(val, "long: ")
        elif k in ("y", "sync"):
            dev.sync_width = _parse_float(val, "sync: ")
        elif k in ("g", "gap"):
            dev.gap_limit = _parse_float(val, "gap: ")
        elif k in ("r", "reset"):
            dev.reset_limit = _parse_float(val, "reset: ")
        elif k in ("t", "tolerance"):
            dev.tolerance = _parse_float(val, "tolerance: ")
        elif k in ("prio", "priority"):
            dev.priority = _atoiv(val, 0, "priority: ")
        elif k == "bits>":
            params.min_bits = _atoiv(val, 0, "bits: ")
        elif k == "bits<":
            params.max_bits = _atoiv(val, 0, "bits: ")
        elif k == "bits":
            params.min_bits = params.max_bits = _atoiv(val, 0, "bits:")
        elif k == "rows>":
            params.min_rows = _atoiv(val, 0, "rows: ")
        elif k == "rows<":
            params.max_rows = _atoiv(val, 0, "rows: ")
        elif k == "rows":
            params.min_rows = params.max_rows = _atoiv(val, 0, "rows: ")
        elif k == "repeats>":
            params.min_repeats = _atoiv(val, 0, "repeats: ")
        elif k == "repeats<":
            params.max_repeats = _atoiv(val, 0, "repeats: ")
        elif k == "repeats":
            params.min_repeats = params.max_repeats = _atoiv(val, 0, "repeats: ")
        elif k == "invert":
            params.invert = _atoiv(val, 1, "invert: ")
        elif k == "reflect":
            params.reflect = _atoiv(val, 1, "reflect: ")
        elif k == "match":
            params.match_len, params.match_bits = _parse_bits(val)
        elif k == "preamble":
            params.preamble_len, params.preamble_bits = _parse_bits(val)
        elif k == "countonly":
            params.count_only = _atoiv(val, 1, "countonly: ")
        elif k == "unique":
            params.unique = _atoiv(val, 1, "unique: ")
        elif k == "decode_uart":
            params.decode_uart = _parse_uart_mode(val)
        elif k == "decode_dm":
            params.decode_dm = _atoiv(val, 1, "decode_dm: ")
        elif k == "decode_mc":
            params.decode_mc = _atoiv(val, 1, "decode_mc: ")
        elif k == "symbol_zero":
            params.symbol_zero = _parse_symbol(val)
        elif k == "symbol_one":
            params.symbol_one = _parse_symbol(val)
        elif k == "symbol_sync":
            params.symbol_sync = _parse_symbol(val)
        elif k == "get":
            if len(params.getter) < GETTER_SLOTS:
                params.getter.append(_parse_getter(val or ""))
            else:
                raise ValueError("Maximum getter slots exceeded (%d)!" % GETTER_SLOTS)
        else:
            _fail("unknown keyword (%s)!" % key)

    if params.min_bits < params.match_len:
        params.min_bits = params.match_len
    if params.min_bits > 0 and params.min_repeats < 1:
        params.min_repeats = 1

    # add getter fields if unique requested
    if params.unique:
        dev.fields = OUTPUT_FIELDS + ("len", "data") + tuple(g.name for g in params.getter if g.name)

    # sanity checks
    if not params.name:
        _fail("missing name!")
    if not dev.modulation:
        _fail("missing modulation!")
    if not dev.short_width:
        _fail("missing short width!")
    if dev.modulation not in (OOK_PULSE_MANCHESTER_ZEROBIT, FSK_PULSE_MANCHESTER_ZEROBIT):
        if not dev.long_width:
            _fail("missing long width!")
    if not dev.reset_limit:
        _fail("missing reset limit!")
    if dev.modulation in (OOK_PULSE_DMC, OOK_PULSE_PIWM_RAW, OOK_PULSE_PIWM_DC):
        if not dev.tolerance:
            _fail("missing tolerance limit!")
    if params.symbol_zero and not params.symbol_one:
        _fail("symbol-one missing!")
    if params.symbol_one and not params.symbol_zero:
        _fail("symbol-zero missing!")
    return dev


@device(key="flex_decoder", name="General purpose decoder", modulation=0, fields=OUTPUT_FIELDS,
        create_fn=flex_create_device, disabled=3)
def flex_decoder(decoder, bitbuffer):
    """Placeholder template: real flex decoders are made with ``flex_create_device(spec)``."""
    return flex_callback(decoder, bitbuffer)
