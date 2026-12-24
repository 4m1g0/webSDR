# Meteor-M LRPT decoder (`websdr/apps/sat/lrpt/`)

A pure numpy/scipy library (no web code) that turns IQ samples of the Meteor-M weather satellites' LRPT downlink
(137.1 / 137.9 MHz) into images. The satellite app (`websdr/apps/sat/`) calls it; it can also be used on its own.

```python
from websdr.apps.sat.lrpt import LrptDecoder, decode_file

dec = LrptDecoder(fs=250_000)          # any fs >= ~100 kS/s; modulation/differential coding are auto-detected
for chunk in iq_chunks:                # complex64, any chunk size; thread-safe w.r.t. status()/images()
    dec.feed(chunk)
dec.flush()                            # end of a recording: decode the frames still buffered
dec.images()                           # {apid: uint8 (rows, 1568)}  APID 64..69 = channels 1..6, grows 8 rows / stripe
dec.status()                           # dict, see below
dec.composite(66, 65, 64)              # RGB uint8 (rows, 1568, 3), per-channel histogram equalisation (equalize=False to skip)
dec = decode_file("pass.wav")          # also .npy, raw .cf32, .s16, .u8 (give fs=...) or a complex ndarray
dec.feed_symbols(re, im)               # soft symbols instead of IQ (meteor_decoder soft files: s[0::2], s[1::2])
```

Constructor options: `modulation='auto'|'qpsk'|'oqpsk'`, `diff=None|'none'|'nrzm'|'symbol'` (None = auto-detect),
`symbol_rate=72000`, `max_cfo=8000` Hz, `rolloff=0.5`, `stride` (packets per image stripe, normally learned).

`status()` keys: `state` (acquiring / searching / locked), `locked`, `modulation`, `diff`, `orientation`, `cfo_hz`,
`carrier_lock` (0.09 = noise, > 0.13 = carrier present), `snr_db` / `evm_pct` (Es/N0 estimate from the decoded frames, not
available for `diff='symbol'`), `symbols`, `frames`, `frames_ok`, `frames_bad`, `rs_corrected`, `rs_failed` (codewords),
`packets`, `vcdu_gaps`, `mcus`, `bad_packets`, `lines` (8-pixel stripes), `channels`, `onboard_ms`, `locks`, `slips`,
`reorients`, `realtime_factor` (signal seconds per CPU second of `feed()`).

## Signal and processing chain

| Stage | Module | What it does |
|---|---|---|
| Resampling | `frontend.StreamResampler` | exact rational polyphase resampling to 4 samples/symbol (288 kS/s), chunk independent |
| AGC, matched filter | `frontend` | block AGC, root-raised-cosine (roll-off 0.5, 10 symbols) |
| Carrier | `frontend.Frontend` | acquisition: 4th-power FFT line (±8 kHz, works for QPSK *and* OQPSK); tracking: block-rate (256 symbols) 2nd-order PLL on the angle of Σy⁴, vectorised derotation. Follows ≥ 80 Hz/s Doppler rate in the tests |
| Timing | `frontend.TimingSampler` | Oerder-Meyr squaring estimator per block (`|y|²` for QPSK, `Re²−Im²` for OQPSK), 2nd-order PLL on position and period (clock error ±0.2 %), cubic Lagrange interpolation; OQPSK samples Q half a symbol later |
| Frame sync | `decoder` | the *encoded* ASM (0x1ACFFC1D through the K=7 code, 52 state-independent coded bits) is correlated with the soft stream under all 8 I/Q rotations/swaps × {plain, rail-differential, NRZ-M}; needs a second peak one frame later. Rotation changes (carrier slips) and symbol slips are tracked frame by frame |
| Viterbi | `conv` | rate 1/2, K=7, polynomials 0x4F/0x6D (171/133 octal), soft decision, **batched over many 1024-step segments with 48-step overlaps** (8 frames at a time), so Python only loops over trellis steps; ≈ 0.05 s per 4 frames (needs 0.45 s of signal) |
| NRZ-M | `conv` | bit-level differential decoding after Viterbi for M2-3/M2-4 |
| Derandomiser, RS | `framing`, `rs` | CCSDS x⁸+x⁷+x⁵+x³+1 sequence; RS(255,223), field poly 0x187, roots β^(112..143) with β=α¹¹, interleave 4, conventional basis (see below), corrects ≤16 bytes per codeword |
| VCDU / M_PDU | `framing` | 6 byte header, 2 byte insert zone, 11-bit first-header pointer, packets spanning frames reassembled per VCID, counter gaps drop the partial packet |
| Image packets | `image`, `jpeg` | APID 64-69: `mcu_id, scan hdr, segment hdr, quality` + 14 MCUs (JPEG-like 8x8 DCT, standard T.81 luminance Huffman tables, quant table = std table scaled by the quality byte) → 112 px of one 8-row stripe; row from the sequence counter, slot and `mcu_id`, so lost packets leave black gaps instead of shifting the image |
| Output | `image` | per-APID arrays (width 1568), RGB composite, histogram equalisation / percentile stretch |

### Which signal do the satellites use? (checked against current documentation, 2026-12)

* **Meteor-M2 (2014)**: QPSK, 72 000 sym/s, rate 1/2 K=7, no differential coding.
* **Meteor-M2-2 / M2-3 / M2-4** ("M2-x 72k"): **OQPSK**, 72 000 sym/s, RRC roll-off 0.5, **NRZ-M** differential coding applied to the
  information bits before the convolutional coder, CCSDS randomiser, RS(255,223) I=4 **without** dual basis. Source: SatDump's pipeline
  file `Meteor-M.json` (`meteor_m2-x_lrpt`: `constellation: oqpsk`, `nrzm: true`, `rs_dualbasis: false`, `rrc_alpha: 0.5`) and the
  transmitter tool lrpt-encoder (README), plus rtl-sdr.com on SDR++ needing an OQPSK switch for M2-3. M2-2 was also seen with a
  per-rail soft differential decode (`meteor_decoder -diff`); that variant is implemented as `diff='symbol'`.
* An **80 ksym/s interleaved** mode exists (SatDump `meteor_m2-x_lrpt_80k`; `meteor_decoder -int`): **not implemented** (needs the
  36-branch convolutional de-interleaver and resynchronisation).
* The task text mentioned CCSDS dual-basis Reed-Solomon: Meteor LRPT does not use it (SatDump `rs_dualbasis: false`; meteor_decoder has
  no basis conversion and decodes real signals). Not implemented.
* I did not find the Roscosmos/Planeta interface document itself; layouts follow meteor_decoder and SatDump (both GPL-3.0) and CCSDS 131.0-B / 133.0-B.

## Validation: what is verified and on what

**Real data (obtained from public repositories, kept outside this repository, never redistributed):**

1. `jmfriedt/meteor-m2` `extrait.s` (no licence stated; used only locally): 11 MB of int8 soft symbols from a **real Meteor-M2 reception**
   (QPSK, 5.6 Msym = 681 frames). `LrptDecoder.feed_symbols` locks (plain QPSK, rotation found automatically), the first ~320 frames
   (~40 s) are all RS-clean, and it produces a recognisable Europe/Alps false-colour picture (APIDs 64, 65, 68, 480 rows). Overall
   597 of 681 frames pass RS; the rest are the fading end of the pass, where the original demodulator also slips its phase every few
   frames (the decoder follows the rotation changes). A per-frame "oracle" that knows the grid and tries all 8 rotations gets 591.
   This verifies: conv code conventions (the encoded ASM equals the correlation word of meteor_decoder), Viterbi, derandomiser,
   RS, VCDU/M_PDU parsing, packet reassembly, Huffman/quantisation/IDCT, row placement with APIDs 64/65/68.
2. `ktauchathuranga/lrpt-encoder` (MIT) `satdumped/meteor_m2-x_lrpt.cadu`: CADU frames that **SatDump** produced from a signal made by a
   third-party Meteor-M2-4-style encoder. All 1067 frames are RS-clean, 8401 packets, 3 x 1568 x 1568 px; every pixel of the three
   channels equals SatDump's own output (`satdump1-3.png`) to ±1 (mean abs. difference 0.01). It verifies the M2-x packet format and
   the whole data layer against SatDump. (Not an RF signal, and the stream itself is synthetic.)
3. Not verifiable here: nothing was received with an antenna, and I found no public **IQ** recording of Meteor-M2-3/-4 that could be
   downloaded non-interactively (the sigidwiki sample is on mega.nz). **The RF front end (resampling, matched filter, carrier and timing
   recovery, OQPSK handling, NRZ-M) has only been tested against my own synthetic transmitter.** The OQPSK/NRZ-M parameters
   come from SatDump's configuration and the lrpt-encoder, not from a measured M2-3/M2-4 signal.

   Optional tests for 1 and 2 run when `LRPT_REAL_SOFT`, `LRPT_REAL_CADU` (and `LRPT_REAL_CADU_REF`) point to the files
   (`tests/test_lrpt_real.py`; skipped otherwise).

**Synthetic (the rest of the test-suite):** `tests/lrpt_synth.py` is an independent encoder (image → MCU/Huffman → packets → VCDU → RS →
randomise → ASM → [NRZ-M] → convolutional coder → [rail differential] → QPSK/OQPSK → RRC → resample → CFO, Doppler drift, clock
error, noise, I/Q rotation/swap). Results (250 kS/s, 3 channels):

| Case | Result |
|---|---|
| QPSK / OQPSK, none / NRZ-M, 144 kS/s, 250 kS/s, 288 kS/s, 1 MS/s, ±3 kHz CFO, ±40 Hz/s drift, ±25 ppm clock, Es/N0 8 dB | all frames RS-clean, images identical to the lossless-channel decode |
| all 4 phase rotations and I/Q swap | resolved automatically |
| Es/N0 3.5 dB (QPSK, drift 50 Hz/s, 15 ppm) | ≥ 90 % of the frames decode, RS actively correcting |
| Es/N0 2 dB, NRZ-M OQPSK, 8 stripes | 28/28 frames OK (RS corrects ~590 bytes); plain QPSK 27/28 (first frame lost) |
| rail-differential variant | needs ~2.5 dB more |
| 20 % noise dropout / 1.2 s noise before the pass / 80 Hz/s Doppler sweep | relocks, correct row placement / locks / no errors |
| noise only | never locks, no images |
| roll-off mismatch (tx 0.35 / 0.6, rx 0.5) | still decodes |

Unit tests use known vectors: ASM, the 255-byte randomiser period (hash of the meteor_decoder table), the RS generator polynomial
(equal to meteor_decoder's), the encoded-ASM correlation word of meteor_decoder, the T.81 Huffman codes, quantisation scaling, DCT.

## Speed

Measured with `taskset -c 5` (one core of this workstation, Python 3.15, numpy 2.5, scipy 1.18; includes the first 0.45 s acquisition
and, for `auto`, the double QPSK/OQPSK front end until the sync is found), 4.8 s synthetic pass at 8 dB:

| Input rate | modulation auto | modulation fixed |
|---|---|---|
| 144 kS/s | 2.7x realtime | 3.0x |
| 250 kS/s | 2.6x | 2.7x |
| 1 MS/s | 1.6x | 1.6x |

(The 1 MS/s case is dominated by the polyphase resampler; give the decoder a pre-decimated stream if CPU is tight.) Realtime factors
below 2 on a slow laptop are possible: `status()["realtime_factor"]` reports it live. Memory grows with the image (3 channels x 1568 px
x rows).

### Optional C version (`websdr/native/`)

The table above is the numpy code. The heaviest loops (filters, mixer, carrier and timing loops, Viterbi, Huffman) also exist in C
(`websdr/native/lrpt.c` and `dsp.c`). They are compiled in the background the first time they are needed, with the C compiler of the computer (`gcc`,
`clang` or `zig`), into `~/.cache/websdr/native`. Until they are ready, or without a compiler, the numpy code runs; nothing is installed.
`WEBSDR_NATIVE=0` turns them off.

| Same workstation, one core | numpy | C |
|---|---|---|
| Satellite app decoder, 1.92 MS/s, demo pass | 52 % of a core | 10 % |
| Real Meteor-M2 soft symbols (item 1 above, no RF front end) | 13.5 s | 3.1 s |

Both versions give the same images, byte for byte, in the second case and in `tests/test_native_lrpt.py`; in the first, the same 70 frames. Viterbi and Huffman are exact; the
front end can differ in the last bits of the soft symbols. Not measured on a Raspberry Pi yet.

## Limits / not done

* No live RF validation (see above); no IQ of M2-3/M2-4 was available. If a real pass does not lock, try `modulation='qpsk'|'oqpsk'`,
  `diff='nrzm'|'none'|'symbol'`, a different `rolloff`, and check the SDR's gain and sample rate (≥ 144 kS/s, ideally 250 kS/s-1 MS/s).
* 80 ksym/s interleaved transmissions unsupported; dual-basis RS not applicable.
* Fixed 8 kHz capture range (parameter `max_cfo`); Doppler rate up to ~80 Hz/s tested.
* APID 70 time packet: only a best-effort time of day (`onboard_ms`, field offsets from meteor_decoder); the line time stamps of the
  image packets are not used. Channel-to-row mapping assumes the usual 14 packets/channel + 1 housekeeping packet cycle (learned from
  the first repeated packet; override with `stride`).
* A frame with any failed Reed-Solomon codeword is discarded whole (as in meteor_decoder); no "fill missing lines" interpolation.
* No geometric correction (swath is not rectified) and no thermal calibration; RGB is a plain channel composite.
