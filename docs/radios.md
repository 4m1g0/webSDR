# Supported radios

| Radio | Tools needed | Notes |
|---|---|---|
| RTL-SDR (any RTL2832U dongle) | `rtl_tcp`, `rtl_sdr`, `rtl_test` | The reference receiver; every app is built around it. |
| HackRF One, HackRF Pro | `hackrf_info`, `hackrf_transfer` (package `hackrf`) | 1 MHz - 6 GHz, 8-bit. The Pro is the same protocol; use a libhackrf release that knows the board (2025 or later). |
| ADALM-Pluto (PlutoSDR) | `iio_info`, `iio_attr`, `iio_readdev` (package `libiio-utils`) | 12-bit, 325 MHz - 3.8 GHz with the stock firmware (70 MHz - 6 GHz once unlocked). USB or network. |

No Python packages and nothing to compile: the radios are driven through those command line tools, like the RTL-SDR.

## How they appear
At start (and on *Rescan* in the receiver menu) `websdr` lists every radio it finds as a **receiver** of the pool: `rtl0`, `hackrf0`,
`pluto0`... Apps lease them exactly like dongles (several radios at once, preemption, the analyzer using the idle ones).
Plugging a radio in or out is detected by itself on Linux: the USB bus (`/sys/bus/usb/devices`) is watched every 2 s and the radios are re-listed only when a known one (RTL2832U, HackRF, Pluto) appears or disappears; the *Rescan* button remains for network Plutos and other systems. A vanished radio is shown as *absent* and comes back by itself. `--no-scan` skips discovery. A Pluto that discovery cannot see (some network setups) is added with `--pluto ip:192.168.2.1`
(repeatable). `--devices` still selects only RTL-SDR indices.

## What differs from an RTL-SDR
* **Sample rate**: the apps ask for 1 - 2.56 MS/s, below what these radios do natively (HackRF about 2 MS/s, Pluto about 2.1 MS/s).
  The radio then runs at an integer multiple of the requested rate and the stream is filtered and decimated, so the app gets exactly the rate it asked for.
* **Gain**: the apps use one RTL-style figure in dB (`auto` = automatic). HackRF: split into LNA (steps of 8 dB) and VGA (steps of 2 dB),
  *auto* = 40 dB equivalent; the +14 dB RF amplifier stays off unless `WEBSDR_HACKRF_AMP=1`. Pluto: *auto* = slow-attack AGC, otherwise manual gain 0 - 73 dB.
* **Retuning**: the Pluto retunes live. `hackrf_transfer` cannot, so a frequency, gain or rate change restarts it (about 0.2 s): the
  analyzer sweeps a little slower on a HackRF than on an RTL-SDR.
* **PPM** is applied as a frequency offset.
* **TETRA** works on them too (the tab reads IQ from the pooled device instead of `rtl_sdr`).
* **Transmitting** is only offered for the HackRF, by the Transmit app (`docs/tx.md`); wideband 20 MS/s views are not exposed.
* **Bias tee** (power for an LNA through the cable): switchable on the RTL-SDR only, see `docs/receivers.md`.

## What is verified
The backends are tested against stand-in command line tools (`tests/fakebin`, `tests/test_backends.py`): the argument mapping, the
decimation (tone frequency), retune, discovery output parsing and the pool. **Nothing has been run with a real HackRF or Pluto**, so the
exact option spellings of your installed `hackrf_transfer` / `iio_attr` / `iio_readdev` version and the output of `hackrf_info` / `iio_info -s`
for the Pro and the Pluto are assumptions until tried; if a radio is not listed or fails to start, the receiver shows the tool's own error message.
