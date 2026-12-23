# DMR

Listens to one 12.5 kHz DMR channel (ETSI TS 102 361, Tier I, II and III air interface) and shows what happens on its two time slots: calls,
talker alias, position, text messages and control signalling. Voice is decoded with the bundled mbelib.

## Use

* Type the channel in MHz, use ◀ ▶ (12.5 kHz) or click a signal in the spectrum (snaps to 6.25 kHz). `dmr/?freq=446106250` opens a channel. The
  page remembers the last one, and applies it only when nobody else is connected, because the receiver is shared.
* The hardware is tuned 64 kHz above the channel so that its DC spike stays out of the way. Nothing in the page needs that number.
* **Sync** says repeater, simplex (mobile sync words) or direct (TDMA direct mode); **CC** is the colour code; **BER** the wrong bits seen by the
  error correction; **MER** the cleanliness of the four levels; **offset** the frequency error, followed up to about ±2.5 kHz.
* A click on a call shows its details. `CSV` downloads the history (the last 1000 calls, in memory only).
* Repeater: tune to its output. The input frequency carries the mobiles, one slot each.

### Voice

The AMBE+2 vocoder is [mbelib](https://github.com/szechyjs/mbelib) 1.3.0 (ISC licence). Its sources, only the files that DMR needs and unmodified, are in
`websdr/apps/dmr/mbelib/`. The first time the server starts, `voice.py` compiles them with `gcc`, `clang` or `zig cc` into `~/.cache/websdr/mbelib/`
(nothing is downloaded) and calls the result through ctypes. Without a compiler an installed `libmbe` is used; if there is none either,
one is installed with pip (`ziglang`) in the background when DMR is first opened. Meanwhile, or if that fails, the page says so and everything
else works.

AMBE+2 is covered by patents of DVSI in some countries. The licence of mbelib covers its copyright, not those patents: check your situation before
you distribute or sell something that includes it.

Encrypted calls are listed with a lock and never decoded: voice bursts are held back until the link control says the call is clear, and are thrown
away if it is encrypted, protected or from an unknown manufacturer. No decryption is attempted.

## Interfaces

* WebSocket `dmr/ws`: described in `websdr/apps/dmr/app.py` and `tracker.py`.
* `dmr/api/calls`, `dmr/api/messages`, `dmr/api/events`: JSON, or a table with `?format=csv`. `dmr/api/status`.
* `DmrApp.on_call_audio(call, pcm, rate)`: attribute, `None` by default. Called when a clear call with decoded voice ends, with the call as in the
  API, int16 samples and 8000. It runs in the capture thread: hand the data to another thread and return.

## Inside

| File | What |
|---|---|
| `dsp.py` | IQ → 32 kHz → FM → matched filter (96 kHz) → sync correlation → bursts of one or two slots; offset, deviation, timing and polarity |
| `coding.py` | Hamming, Golay, QR, BPTC (196,96), embedded LC, short LC, CACH, rate 3/4 trellis, RS (12,9), CRC-8/9/16/32 and masks |
| `parser.py` | link control, alias, GPS, CSBK, short LC, data headers, packets, text messages |
| `tracker.py` | calls, packets and messages of each slot |
| `voice.py` | AMBE frame layout, build and interface of mbelib |
| `mbelib/` | the vocoder, C sources by its author |
| `synth.py` | encoder, modulator and the demo repeater at 446.15625 MHz (`--demo`) |

A sync word alone proves nothing: in noise one shows up every few minutes. A call without a readable header is announced after three consecutive
bursts that make sense; anything with a valid CRC is believed at once.

## Measured (synthetic signals, white noise; SNR in 12.5 kHz)

| SNR | calls with LC header identified | late entry identified | BER shown |
|---|---|---|---|
| 5 dB and more | 20 / 20 | 20 / 20 | 3.8 % at 5 dB, 1.2 % at 7 dB, 0.5 % at 8 dB |
| 4 dB | 18 / 20 | 6 / 20 | 5.7 % |
| 3 dB | 2 / 20 | 0 / 20 | 7.4 % |

1.8 s calls. Also decoded at 12 dB with ±2.5 kHz of offset, 0.75 to 1.3 times the deviation, ±100 ppm of symbol clock and inverted spectrum.
80 minutes of noise gave no call and no event. CPU: about 8 % of a core with both slots busy, 6 % on noise.

## What was checked against what

The encoder used in the tests and the demo is ours, so agreement with it proves little. Independent checks:

| Item | Confirmed with |
|---|---|
| Sync words | identical in MMDVMHost, dsd-fme and ok-dmrlib |
| Golay (20,8), QR (16,7) | all 256 / 128 code words equal to the tables of MMDVMHost |
| BPTC (196,96), CRC-CCITT, PI / CSBK / data header masks, RS (12,9) with both LC masks | captured Hytera, Motorola and BrandMeister bursts, no residual errors |
| Trellis, CRC-9 (rate 3/4 mask), CRC-32 | captured blocks and packets |
| Embedded LC, 5-bit checksum, short LC, CRC-8, alias | published vectors, also re-encoded bit by bit |
| AMBE interleaving | the two Golay words of 90 captured voice frames decode without errors; the unprotected bits only by comparing tables |
| Text messages | a captured acknowledgement and field layouts of ok-dmrlib; whole text messages only with our encoder |

The captured bursts and vectors come from the tests of [ok-dmrlib](https://github.com/OK-DMR/ok-dmrlib). Tables were typed in from or compared with
[MMDVMHost](https://github.com/g4klx/MMDVMHost) and [dsd-fme](https://github.com/lwvmobile/dsd-fme); see the file headers.

The bundled mbelib is run in the tests on the silence frame (quiet) and on random spectra, whose loudness follows the gain sent.

**Not checked**: a real signal over the air, and how real speech sounds (no recording was available).

## Limits

* One channel at a time; Tier III grants are listed, not followed.
* CSBKs, link control and packets of manufacturers that the standard does not define are shown as hexadecimal. CRC-9 masks of rate 1/2 and rate 1,
  the masks of MBC and direct mode are from the tables only.
* Unified data transport (UDT) contents and reverse channel messages are not decoded, and only the first continuation block of an MBC is used.
* Without a header, the numbers of a call appear after a complete embedded link control: up to about 0.7 s. The page and the call list show it as
  "joined late".
