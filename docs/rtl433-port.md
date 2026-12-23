# Porting rtl_433 to Python

## Status

* **395 of the 397 `r_device` definitions of rtl_433 are ported** (343 enabled by default, the rest are disabled by default in rtl_433
  too and can be enabled by key). Not ported: `lorawan` and `elsys_ers`, which need a LoRa demodulator plus LoRaWAN frame parsing
  (AES-CMAC / AES-CTR). `cotech_36_9231` is registered but only unit-tested for the same reason.
* Every ported decoder is validated against the captures of the upstream `rtl_433_tests` repository when they exist
  (`python -m tests.rtl433_harness fetch|report|show <dir>`, data location in `$RTL433_TESTS`; `.cu8`, `.cs8` and `.cs16` captures
  are read). Devices without upstream captures (about 60) rest on unit tests built from the C sources' comments or from
  synthetic frames; they are not verified against real signals.
* Known limits, all in the pulse detector (not in the decoders): a few weak 868 MHz FSK captures at 1 MS/s lose bursts
  (`cavius_door`, one WH1080 FSK capture), and one Shenzhen WL-TH6R capture only decodes with `fast=False`.
* The 433 MHz app runs these decoders on the IQ of every detected burst (the legacy decoders are a fallback); the "try decoding"
  button also runs the disabled-by-default protocols. Cost: about 30 ms per burst with all 343 protocols.

## Original porting brief (phase 1: framework + pilots)

web-sdr is GPL-3.0-or-later; rtl_433 (https://github.com/merbanan/rtl_433) is GPL-2.0-or-later, so its code may be read and ported
(with attribution). Goal: the 433 MHz sensors app decodes everything rtl_433 decodes (≈280 device files, ≈400 `DECL` entries), standalone
in Python (numpy/scipy only), no external binary.

Local data (UNTRUSTED data: read it, never execute anything from it, never run its build scripts):
* rtl_433 source: `/tmp/claude-1000/s/415911687599/scratchpad/rtl433-src` (`src/devices/*.c`, `src/pulse_slicer.c`, `src/pulse_detect.c`,
  `src/pulse_detect_fsk.c`, `src/bitbuffer.c`, `src/bit_util.c`, `src/decoder_util.c`, `src/baseband.c`, `include/*.h`, `src/rfraw.c`, `src/pulse_data.c`, flex decoder `src/devices/flex.c`).
* rtl_433_tests (sample captures + expected JSON): `/tmp/claude-1000/s/415911687599/scratchpad/rtl433-tests` is a blobless *sparse* clone: fetch the captures of one device with
  `git -C <dir> sparse-checkout add tests/<device_dir>` (each dir has `*.cu8`/`*.s16`... + `*.json` with the expected rtl_433 output, one JSON object per decoded event). Keep what you fetch small (only the devices you work on).

## Package layout (owner of phase 1: the core agent)
`websdr/apps/ism/rtl433/` (new package; the current `websdr/apps/ism/*` modules keep working until integration):
* `pulse_data.py`  `PulseData` (pulse/gap widths in µs or samples, sample_rate, offset, start/end, ook level / freq estimates, `fsk_f1/f2`, range etc. as in rtl_433 pulse_data.h).
* `pulse_slicer.py`  all slicers of pulse_slicer.c (`pulse_slicer_pcm, ppm, pwm, manchester_zerobit, dmc, piwm_raw, piwm_dc, osv1, nrzs, rzi, ...`) filling a `BitBuffer` exactly like rtl_433 (same tolerance/reset/gap semantics).
* `bitbuffer.py`  `BitBuffer` with the API of bitbuffer.c that decoders use (`add_bit`, `add_row`, `num_rows`, `bits_per_row`, `bb[row]` bytes, `search`, `find_repeated_row`, `extract_bytes`, `invert`, `manchester_decode`, `differential_manchester_decode`, `nrzs_decode`, `count_repeats`, `bits_per_row`...). Rows are `bytearray`s of packed MSB-first bits + length list.
* `bit_util.py`  everything in bit_util.c / decoder_util.c that decoders call (crc8, crc8le, crc16, crc16lsb, crc16_ccitt, lfsr_digest8/16, add_bytes, xor_bytes, parity, reverse8, reflect, bitrow_get_bit, extract_nibbles_4b1s, ...), same names in snake_case and same semantics.
* `registry.py`  `@device(name=..., modulation=..., short_width=..., long_width=..., reset_limit=..., gap_limit=..., sync_width=..., tolerance=..., fields=[...], disabled=False, priority=0)` decorator for a decode function `fn(dev, bb) -> list[dict] | int` returning decoded events or an rtl_433 negative code (ABORT_LENGTH, ABORT_EARLY, FAIL_MIC, FAIL_SANITY); multi-device files and `create_fn` variants are expressed as factories. Auto-discovers modules under `devices/`.
* `output.py`  helpers that build the event dict with the SAME keys/ordering/rounding rtl_433 prints in JSON (`model`, `id`, `channel`, `battery_ok`, `temperature_C`, `humidity`, `mic`, ...), `data_make`-style (`Data` helper with `.str/.int/.dbl/.fmt`...) so events compare equal to the expected JSON of rtl_433_tests (ignore `time`, `protocol`, `rssi/snr/noise`, `mod`, `freq` and similar run metadata).
* `runner.py`  `decode_pulses(pulse_data, devices=None) -> list[dict]`: for each registered device, slice the pulse train with its modulation/timing parameters, call its decoder, dedupe like rtl_433 (priority, same-event repeats), and attach the run metadata (`freq`, `rssi`, `snr`, `noise`, `mod`).
  Also `decode_iq(samples_cu8, sample_rate, freq=...)`: AM/FM demod -> pulse detection (port `pulse_detect.c` OOK level estimator with `pulse_detect_package`, and `pulse_detect_fsk.c` for FSK; vectorise with numpy where the algorithm allows, else a tight loop in chunks; compare against the existing detector in `websdr/apps/ism/dsp.py`/`pulses.py` on the captures and keep the one with the better decode rate) -> `decode_pulses`.
* `flex.py`  the flex decoder (`-X "n=name,m=OOK_PWM,s=..,l=..,r=..,..."` spec string parser and generic decoder incl. `match`, `preamble`, `bits`, `get=` field extraction, `countonly`, `unique`, `invert`, `reflect`...): this is the way users will define their own protocols in the UI.
* `devices/`  one module per rtl_433 device source file, named like the C file (`nexus.py` for nexus.c).
* `rfraw.py`  parse/emit the rtl_433 `rfraw` / `.ook`/`.json` pulse formats (used by the pulse analyzer and tests).
* `tests/rtl433_harness.py` + `tests/test_rtl433_core.py`: harness that, for a device directory name, fetches the captures (sparse checkout), runs `decode_iq` on every capture and compares to the expected JSON; env var `RTL433_TESTS` overrides the location, tests skip if the data is missing. Also unit tests for slicers/bitbuffer/crc/flex using vectors from rtl_433's own comments/tests (e.g. the `src/devices/*.c` example data in comments, `tests/` of the rtl_433 repo if present).

## Rules for every ported file
* Header comment: `Ported from rtl_433 src/devices/<file>.c (GPL-2.0-or-later), Copyright (C) <original authors/years from the C header>.` Keep decoding logic identical (same checks, same return codes, same output keys and units).
* Python >= 3.10, numpy only where needed; code/comments in English; no new third-party deps.
* The device decoders must not do I/O and must be pure functions of the BitBuffer.
* Every device gets (a) validation against its rtl_433_tests captures if they exist and (b) at least one unit test built from the example data in the C file's comments when present; unfixable differences are listed, never hidden.

## Phase 1 deliverable (core agent)
The package above with a documented API (docstrings + a `docs/rtl433-port.md` section "Writing a device" with a complete worked example), the harness, tests, and ~10 pilot device ports covering every modulation family (e.g. `nexus` PPM, `fineoffset` PWM/PCM family, `oregon_scientific` manchester, `lacrosse_tx`, `acurite` PWM, `generic_remote`, `prologue`, `hideki`, one FSK PCM device such as `fineoffset_wh1050` or `ambient_weather`, one DMC/NRZS/OSV1 if easy) whose pass rate on the real captures you report (decoded events matching expected / expected events). Report how the pulse detection compares to the legacy one. Do NOT touch the existing app files (`websdr/apps/ism/*.py`, static, tests/test_ism.py); phase 3 integrates.

## Writing a device

A device is one Python function plus a `@device(...)` decorator, in `websdr/apps/ism/rtl433/devices/<c_file_name>.py`. The framework is a
line-by-line port of rtl_433, so porting a `.c` file is mostly mechanical: keep the C structure, names (snake_case), checks, return codes and
output keys, and add the header comment `Ported from rtl_433 src/devices/<file>.c (GPL-2.0-or-later), Copyright (C) <authors/years>.`.

### Worked example (a decoder with a CRC, from a C file with one `r_device`)

C (abridged):

```c
static int foo_callback(r_device *decoder, bitbuffer_t *bitbuffer) {
    int r = bitbuffer_find_repeated_row(bitbuffer, 2, 40);
    if (r < 0) return DECODE_ABORT_EARLY;
    uint8_t *b = bitbuffer->bb[r];
    if (crc8(b, 5, 0x31, 0x00)) return DECODE_FAIL_MIC;
    int id = b[0];
    int temp_raw = (int16_t)((b[1] << 8) | b[2]);
    float temp_c = temp_raw * 0.1f;
    /* clang-format off */
    data_t *data = data_make(
            "model",         "",            DATA_STRING, "Foo-T1",
            "id",            "",            DATA_INT,    id,
            "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
            "humidity",      "Humidity",    DATA_COND, b[3] != 0xff, DATA_FORMAT, "%u %%", DATA_INT, b[3],
            "mic",           "Integrity",   DATA_STRING, "CRC",
            NULL);
    decoder_output_data(decoder, data);
    return 1;
}
r_device const foo = { .name = "Foo T1", .modulation = OOK_PULSE_PPM, .short_width = 500, .long_width = 1500,
        .gap_limit = 2000, .reset_limit = 9000, .decode_fn = &foo_callback, .fields = output_fields, .priority = 10 };
```

Python (`devices/foo.py`):

```python
"""Foo T1 temperature sensor.

Ported from rtl_433 src/devices/foo.c (GPL-2.0-or-later), Copyright (C) 2020 Jane Doe.
"""
from ..bit_util import crc8, f32, s16
from ..constants import (DATA_COND, DATA_DOUBLE, DATA_FORMAT, DATA_INT, DATA_STRING, DECODE_ABORT_EARLY,
                         DECODE_FAIL_MIC, OOK_PULSE_PPM)
from ..output import data_make
from ..registry import device


@device(key="foo", name="Foo T1", modulation=OOK_PULSE_PPM, short_width=500, long_width=1500, gap_limit=2000,
        reset_limit=9000, priority=10, fields=["model", "id", "temperature_C", "humidity", "mic"])
def foo_callback(decoder, bitbuffer):
    r = bitbuffer.find_repeated_row(2, 40)
    if r < 0:
        return DECODE_ABORT_EARLY
    b = bitbuffer.bb[r]                         # writable view of the row bytes (like uint8_t *)
    if crc8(b, 5, 0x31, 0x00):
        return DECODE_FAIL_MIC
    id_ = b[0]
    temp_raw = s16((b[1] << 8) | b[2])           # (int16_t) cast
    temp_c = f32(temp_raw * f32(0.1))            # float arithmetic: 0.1f
    decoder.output_data(data_make(
        "model", "", DATA_STRING, "Foo-T1",
        "id", "", DATA_INT, id_,
        "temperature_C", "Temperature", DATA_FORMAT, "%.1f C", DATA_DOUBLE, temp_c,
        "humidity", "Humidity", DATA_COND, b[3] != 0xff, DATA_FORMAT, "%u %%", DATA_INT, b[3],
        "mic", "Integrity", DATA_STRING, "CRC"))
    return 1
```

Nothing else is needed: `registry.discover()` imports every module in `devices/`, the runner slices the pulse train with the declared modulation and
timings and calls the function.

### The decorator

`@device(key, name, modulation, short_width, long_width, reset_limit, gap_limit, sync_width, tolerance, priority, disabled, fields)`; timings are in
**microseconds** exactly as in the `r_device` struct (copy them 1:1). Constants (`OOK_PULSE_PPM`, `FSK_PULSE_PCM`, ...) live in `constants.py` with the C names.
* `key` is the **C variable name of the `r_device`** (`fineoffset_WH25`, `lacrossetx`, `nexus_sauna`). It selects the protocol number
  (`protocols.py`: position in rtl_433's `DEVICES` list, i.e. the `-R` number; unlisted keys get protocol 0) and thus the run order. Default: the function name.
* One C file with several `r_device`s -> stack several `@device(...)` decorators on the same function, or on different functions (see `nexus.py`, `fineoffset.py`).
  `disabled`: 0 enabled by default, 1 off by default (still selectable by key), 2/3 hidden; copy the value from the C struct.
* `priority`: like C, devices of a lower priority run first; higher priorities only run if no event was produced for the package.
* `create_fn` (a factory `str -> Device`) is only used by the flex decoder.

### Decoder function

`fn(decoder, bitbuffer) -> int | list[dict] | dict | None`
* Return the **number of decoded messages** (> 0) or one of `DECODE_ABORT_LENGTH` (-1), `DECODE_ABORT_EARLY` (-2), `DECODE_FAIL_MIC` (-3),
  `DECODE_FAIL_SANITY` (-4) / 0, exactly what the C function returns. Returning > 0 without emitting an event is a bug (`registry.STRICT = True`, set by the tests, raises).
* Emit events with `decoder.output_data(data_make(...))` as many times as C calls `decoder_output_data` (or return the event dict / a list of dicts instead).
* `decoder.log(level, func, msg)`, `decoder.logf(level, func, fmt, *args)`, `decoder.log_bitrow(level, func, bits, nbits, msg)`, `decoder.log_bitbuffer(level, func, bitbuffer, msg)`
  mirror `decoder_log*` (silent unless `decoder.verbose >= level`).
* Per-run state (C `decoder_user_data` / `static` caches): `decoder.decode_ctx` (a dict private to the run). No module level mutable state, no I/O.
* Helper functions of the C file are plain module-level functions; a C callback that calls another callback (e.g. `fineoffset_WH25_callback` -> `fineoffset_WH24_callback`) is a plain Python call.

### `data_make` (output.py)

`data_make(key, pretty_key, [DATA_FORMAT, fmt] [DATA_COND, cond] ..., DATA_xxx, value, ...)` is the C varargs call 1:1 (the trailing `NULL` is optional).
It returns an ordered dict: keys keep the C order, entries with a false `DATA_COND` are dropped (the same key may appear several times with different conditions, e.g.
`"model"`), `DATA_INT` wraps to a C `int`, `DATA_FORMAT` is accepted and ignored (events keep numbers, JSON rounds doubles to `%.3f` in `to_json`), `DATA_ARRAY`
takes `data_array(DATA_INT|DATA_STRING|DATA_DATA, values)` (or a plain list). `data_int/dbl/str/hex(first, key, pretty, fmt, val)` append to an existing event.

### BitBuffer (bitbuffer.py)

`bitbuffer.num_rows`, `bitbuffer.bits_per_row[row]`, `bitbuffer.bb[row]` (a **writable view** of the bytes of that row, indexable beyond the row end like the C
pointer; decoders may modify it, e.g. `b[0] = ~b[0] & 0xFF`), plus the C functions as methods: `add_bit`, `add_row`, `invert`, `nrzs_decode`, `nrzm_decode`,
`extract_bytes(row, pos, out, nbits)` (out: `bytearray`), `search(row, start, pattern_bytes, nbits)` (returns `bits_per_row[row]` when not found), `manchester_decode(row, start, out_bb, max)`,
`differential_manchester_decode`, `compare_rows`, `count_repeats`, `find_repeated_row(min_repeats, min_bits)`, `find_repeated_prefix`, `parse("{24}a9878c")`, `codes()`.
Build test inputs with `BitBuffer.from_code("{24}a9878c{24}a9878c")` (rows are separated by the next `{n}`, `/` also starts a row).
Module functions: `bitrow_get_bit/byte`, `bitrow_hex`, `bitrow_code`.

### bit_util (bit_util.py)

Same names as C, byte-sequence arguments accept `bytes`, `bytearray`, `memoryview` or a list: `crc4/7/8/8le/16/16lsb`, `crc16_ccitt`, `lfsr_digest8/_reverse/_reflect/16`, `add_bytes` (returns
the full sum, mask with `& 0xFF` when C stores it in a `uint8_t`), `xor_bytes`, `add_nibbles`, `parity8`, `parity_bytes`, `reverse8/32`, `reflect_bytes/nibbles/4`,
`extract_nibbles_4b1s`, `extract_bytes_uart_8n1/8n2/8o1`, `extract_bits_symbols`, `ccitt_whitening`, `ibm_whitening`. In-place functions (`reflect_bytes`, whitening...) modify the
buffer you pass, so pass a `bytearray`/row view.

### C semantics you must reproduce

Python ints are unbounded and floats are doubles; the C code is not:
* Casts and storage: `u8()`, `u16()`, `u32()`, `s8()`, `s16()`, `s32()` from `bit_util` (`(int16_t)((b[1] << 12) | (b[2] << 4))` -> `s16(...)`; `uint8_t x = a + b` -> `u8(a + b)`).
  Right shift of negative numbers is arithmetic in both languages; division and modulo of negative numbers truncate toward zero in C (`int(a / b)` or `-(-a // b)`, not `//`).
* `float` arithmetic: `f32(x)` rounds to single precision. Write `f32(raw * f32(0.1))` for `raw * 0.1f` and keep `double` expressions (`0.1` without `f`) as plain Python floats; compare values
  against expected JSON only to 3 decimals, but wrong float/double choices show up in `%.3f` for large values.
* `DATA_INT` of an `unsigned` / `uint64` value is converted to a 32 bit `int` by `data_make`.
* C `char buf[]` + `snprintf` -> `"%04d-%02d" % (...)`.

### Testing a device

1. Unit test from example data in the C comments: build a `BitBuffer` with `from_code`, call `dev = get_devices(keys=["foo"])[0]; dev.account(bb)` and compare `dev.events`
   (see `tests/test_rtl433_core.py`, e.g. `test_ambient_weather_vector`). Or go from pulses: `decode_pulses(PulseData.from_us(pairs), devices=get_devices(keys=["foo"]), fsk=False, report_meta=False)`.
2. Validation against the real captures of rtl_433_tests (not stored in this repo):
   ```
   export RTL433_TESTS=<checkout root with tests/>      # or default ~/.cache/websdr/rtl433_tests
   python -m tests.rtl433_harness fetch <dir> ...       # sparse, blobless clone + "git sparse-checkout add tests/<dir>"
   python -m tests.rtl433_harness report <dir> ...      # per capture: expected / strict / lenient / model matches, extra events
   python -m tests.rtl433_harness show tests/<dir>/<file>.cu8   # expected vs got, event by event
   ```
   Only expected events whose `model` string appears in a registered device module count, so unported neighbours never fail your directory. `strict` = identical keys and
   values (floats +-1e-3), `lenient` tolerates renamed keys of older rtl_433 versions. A capture that decodes as something else because the matching device is not ported yet
   (e.g. `prologue/04/g011` is an Alecto V1, the Prologue decoder fires because Alecto is missing) shows up as `extra`: that is expected until that device exists, and is listed in `known_false_positives.json` of rtl_433_tests.
   Add your directory to `PILOT_DIRS` in `tests/test_rtl433_core.py` (samples ~12 captures; `RTL433_FULL=1` runs all).
3. Options of `decode_iq` for debugging: `fsk_mode="classic|minmax|hysteresis|median|auto"`, `use_mag_est=True`, `fast=False`, `exact_filters=True` (bit-exact integer IIR filters of rtl_433, ~2x slower).

### Flex decoder (user defined protocols)

```python
from websdr.apps.ism.rtl433.devices.flex import flex_create_device
dev = flex_create_device("n=doorbell,m=OOK_PWM,s=400,l=800,r=7000,g=1000,match={24}0xa9878c,repeats>=3,get=id:@0:{8}")
events = decode_iq(cu8, 250_000, 433.92e6, devices=[dev])      # or decode_pulses(...)
```

Spec syntax = rtl_433 `-X` (`flex_create_device("help")` raises `ValueError` carrying the help text; errors in a spec raise `ValueError` as well).
`get=` fields: `name:@<bit offset>:{<bits>}` or `:<hex mask>`, optional `:%<fmt>` and a value map `:[0x1:on 0x2:off]` which must come last.

### Pulse files

`rfraw.py`: `rfraw_parse("AA B1 ...")`, `rfraw_emit(pulse_data)`, `load_ook(text)`, `dump_ook(pulse_data)` (rtl_433 `.ook` text format) give/consume `PulseData` that goes straight into `decode_pulses`.

### Known limits of the framework (phase 1)

* Every package is sliced once per matching device; the cost grows linearly with the number of registered devices (~1 ms per device per long OOK package). Phase 3 should cache slicer results per
  `(modulation, timings)` key before registering ~270 devices.
* `bits_per_row`/`bb` follow the 50 rows x 128 bytes layout of rtl_433, including row spill and truncation.
* Pulse detection (`pulse_detect.py`) is a port of `pulse_detect.c` / `pulse_detect_fsk.c` working on numpy-filtered envelopes (the IIR filters use float approximations within +-3 LSB of the integer C filters, `exact_filters=True` is bit exact).
