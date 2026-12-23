# Scanner (`/scanner/`)

The app id and URL are `scanner` (`--open-app scanner`). PMR446 is what it scans by default, but any band can be switched on
with one click (see below).

Scans a list of channels (or sweeps a range), stops on every transmission, demodulates and records it, transcribes the
speech with a **local** OpenAI Whisper model and keeps a searchable log: local time, frequency, mode, duration, signal level and
transcript, without touching anything. It also logs TETRA calls (see below).

> **Legal note.** Listening to and recording radio traffic is regulated. Comply with the law where you are. TETRA services
> and private communications are protected in most jurisdictions, and recording or transcribing them may be illegal even if
> you can receive them. Encrypted TETRA calls are never recorded. You are responsible for how you use this tool.

![Live feed](img/scanner-feed.png)

## Using it

`websdr --open-app scanner` (or `--demo` to try it without a radio). Opening the tab starts scanning PMR446 straight away
(nothing to configure). Three tabs: **Scan**, **Log**, **Settings**.

![Scan tab](img/scanner-feed.png)

* **Header**: the big **Start / Stop** button, one line that says what is happening ("Scanning PMR446 + Marine VHF · 106 channels ·
  0.9 s per cycle", "Listening on 156.8000 MHz · Marine 16 (distress, calling) · NFM"), and two chips: the Whisper state (model, download
  percentage, queue; click it for the transcription settings) and the receivers.
* **Scan tab, quick scan**: a chip per ready-made band (PMR446, LPD433, CB, FRS/GMRS, Marine VHF, NOAA, air emergency, airband 25 / 8.33 kHz,
  2 m, 70 cm, business VHF / UHF) with its channel count. **One click switches a band on or off and the scan is updated at once** (and
  started if it was stopped); combine as many as you like; the line below shows the channels, tuner windows and estimated seconds per cycle.
  A yellow count marks a band that is slow on its own (more than 4 s per pass). Your own entries show as a green *Custom* chip that opens Settings.
* **Now** card: frequency, label ("Marine 16 ship Tx"), mode, level, SNR meter and the spectrum of the current window. Buttons:
  **Hold** / **Resume** (stay on the current window), **Skip** (leave the transmission being recorded; the channel is not reopened for 30 s),
  **Lock out** (never stop on this frequency again) and **Listen live** (hear the recording as it happens).
* **Transmissions** (the feed next to it): time, label and band, frequency / mode / duration, and the text. Search words, filter by band,
  *speech only* hides recordings without recognisable speech, *autoplay* plays new ones. **Click a row (or press Enter) to play it** inline;
  buttons on the row: play, lock out, transcribe again, delete. TETRA calls transcribed by the TETRA tab appear here too (marked TETRA).
* **Log tab**: the same rows with server-side search (words in the transcript, band, days, only with text), pagination, export CSV / JSON of
  the filtered rows, *Transcribe pending* and *Delete matching*.
* **Settings tab** is only for what is yours: a compact table of **custom entries** (single frequency, or from / to / step; mode, bandwidth,
  label, priority, lock; add, edit, remove) with JSON import / export, and a collapsed **Advanced** block with the technical knobs
  (scan mode incl. discovery, squelch and timing, receivers, recording, storage and retention, locked-out frequencies, transcription model,
  language, prompt and download state). Save writes `settings.json`.

Layout checked at 1400x850 and 420 px wide (`img/scanner-narrow.png`); `#log`, `#settings` and `#advanced` in the URL open those tabs.
With the default *Keep scanning when the browser is closed* it carries on unattended (the shell keeps the tab alive in the background;
another app that needs the only receiver will still take it).

### What is scanned
What the scanner scans is saved on the server (`settings.json` in the scanner data directory) and loaded at start. The list is
the union of:
* **Ready-made bands**, each a chip on the Scan tab (any combination). Default: PMR446 only.

  | Band | Channels | Mode |
  |---|---|---|
  | PMR446 | 16 analogue channels, 446.00625-446.19375 MHz, 12.5 kHz | NFM |
  | LPD433 (EU) | 69 channels, 433.075-434.775 MHz, 25 kHz | NFM |
  | CB 27 MHz (EU) | 40 channels, 26.965-27.405 MHz in the EU numbering (ch 23 = 27.255, ch 24 = 27.235, ch 25 = 27.245); AM and FM variants, enable one | AM / NFM |
  | FRS / GMRS (US) | 22 channels around 462 / 467 MHz | NFM |
  | Marine VHF | channels 1-88 (ITU plan). Duplex channels (1-5, 7, 18-28, 60-66, 78-86) are scanned on **both** the ship-transmit and the coast-transmit (+4.6 MHz) frequency, simplex ones once. ch 16 = 156.800 (distress), ch 70 = 156.525 (DSC, digital: you hear the burst only) | NFM 25 kHz |
  | NOAA weather (US) | 162.400-162.550 MHz | NFM |
  | Airband quick list | 121.500 emergency, 123.100 SAR, 122.750 / 123.450 air-to-air, 122.800 unicom, 121.600 | AM |
  | Airband 25 kHz | 118.000-136.975 MHz, 760 channels | AM |
  | Airband 8.33 kHz | 2280 channels (centres every 8.333 kHz) | AM |
  | 2 m / 70 cm amateur | 144-146 MHz, 430-440 MHz in 12.5 kHz steps (161 / 801 channels) | NFM |
  | Business radio VHF / UHF | 150-174 MHz and 450-470 MHz as plain 12.5 kHz ranges; the allocation varies by country | NFM |

  Tower and ATIS frequencies are airport specific, so they are not listed: add yours as single channels. Left out on purpose:
  868 MHz (data / LoRa, not voice), AIS (digital) and the 6.25 kHz digital PMR446 channels (dPMR / DMR need a digital decoder).
* **Custom ranges** (Settings): `start..stop` every `step`, with mode, bandwidth, label, *priority* and *lock*.
* **Single channels**: frequency, mode, bandwidth, label, *priority* and *lock* (never scanned; it also removes that frequency
  from a ready-made band). A single channel overrides the same frequency of a band or range.
* Modes: NFM, AM, WFM (off unless *allow wide FM*), **USB / LSB** (the dial frequency is the carrier, 2.4 kHz; the squelch looks
  at the sideband, not at the carrier). The audio chain is the FM app's `Demodulator`, which provides all of them.
* **Export / Import list (JSON)** (Settings) saves and restores bands, ranges, single channels and lock-outs (a plain subset of the settings;
  `POST api/config` accepts the same keys). The **estimated cycle time** is shown under the chips (channels, tuner windows
  and seconds per pass on one receiver; it does not include priority visits or recordings). A full 8.33 kHz airband plus
  70 cm takes tens of seconds per pass: short calls can be missed, so enable only what you need.
* **Channel list** mode groups the channels in tuner windows (about 66 % of the sample rate): **one retune measures every channel
  inside it at once** with a single FFT, so the 16 PMR446 channels need no retuning at all and 2 MHz of 12.5 kHz channels
  take about 3 windows.
* **Discovery**: sweeps the ranges with the analyzer's engine (`SweepPlan`, `NoiseFloor`, `ActivityTracker`), then locks on
  the occupied channels (snapped to the range grid; the analyzer's classifier may change the mode when the range has no label).
  Uses the ranges only (not the single channels).
* After a retune the stale samples are discarded exactly like the analyzer does (`StreamTap`: everything up to
  `total + chunk + device latency + settle` is skipped), so the retune cost is the hardware latency, not a fixed sleep.

### When it stops, how long it stays
* **Squelch** by SNR with hysteresis: opens at `Open at SNR` (default 9 dB), stays open above `Close below` (6 dB), and also
  closes when the SNR falls `Drop below peak` (12 dB) under the level the transmission had (a strong adjacent carrier left behind
  does not keep the channel open). SNR is measured over 70 % of the channel width so a neighbour's edge cannot easily open or hold
  a channel. The audio comes from the FM app's `Demodulator` with an extra channel filter (bw/2 + 5 kHz) before the discriminator
  so weak NFM clicks less.
* **Hang time** (2 s): after the signal drops it keeps listening; if it comes back the recording continues (the gap is
  stored as silence), otherwise the transmission ends and scanning resumes.
* **Min / max transmission**: blips shorter than 0.6 s are discarded; a transmission longer than 180 s is saved and its
  channel is locked out for 120 s (stuck carrier). A carrier with no audio for 5 s is discarded and locked out.
* **Priority channels**: a priority channel in the current window beats any other and is checked during the hang time; priority
  windows are also visited every `Priority check` seconds (a retune away, only while the current channel is in its hang time).
* **Lock-out**: frequencies never stopped on (chips in Settings; also temporary ones for stuck carriers).
* **CTCSS** tone (38 standard tones) is detected on transmissions of at least 3 s and stored; DCS is not detected.
  The audio is high-passed at 250 Hz so sub-tones are not in the recording.

### Several receivers
With more than one receiver in the pool (`--demo-devices N`, `--devices 0,1`) the scanner keeps one scanning and uses up to
`Extra followers` others (`acquire_extra`, elastic leases: the pool takes them back when another app needs a receiver) to follow
hits, one per transmission, so a long call does not stop the scan. With only one receiver it stops scanning during a call.

## Recording and log
`~/.local/share/websdr/scanner/<YYYY-MM-DD>/<HHMMSS>_<MHz>_<mode>.wav` (`$WEBSDR_SCANNER_DIR` overrides the base; demo mode uses
its `demo/` subdirectory), plain WAV 16-bit mono 16 kHz (8 kHz optional; TETRA is 8 kHz), and `scanner.sqlite` next to it
(stdlib `sqlite3`, WAL, indexes on time, frequency+time, day, STT status and source). Text search ignores case and accents.
Retention: `days` and `GB` limits applied every 10 minutes and on demand; deleting a row deletes its WAV. Nothing is
created on disk until the app is used.

## Transcription
**OpenAI Whisper is the only speech-to-text engine**, run locally on the CPU (int8) by our own thin runtime
(`websdr/apps/scanner/whisper_ct2.py`): the genuine Whisper weights, converted for CTranslate2 (`Systran/faster-whisper-*` on
Hugging Face), log-mel features in numpy (checked bit for bit against the faster-whisper feature extractor), the `ctranslate2`
model and the Hugging Face `tokenizers` tokenizer. It does **not** use `faster-whisper`, PyAV, `huggingface_hub`, torch or
any compiled helper beyond `ctranslate2` and `tokenizers`, so it installs everywhere those two have wheels
(wheels checked for CPython 3.10-3.13 and 3.15 on x86-64 Linux; `tokenizers` 0.23 is a stable-ABI wheel). `NullTranscriber` and `FakeTranscriber` exist for tests and `--demo` only
and are not offered in the UI.

**Nothing to install by hand.**
* `pip install -e .` pulls `ctranslate2` and `tokenizers` (regular dependencies; the old `[stt]` extra is an empty alias).
* If either is missing in an existing environment, the scanner runs **one** automatic `python -m pip install ctranslate2 tokenizers`
  in a background thread (never in the scan loop or the web server), shows *installing speech engine...* and, if it fails,
  a one-line message with the exact command (no traceback). Set `WEBSDR_STT_OFFLINE=1` to forbid it.
* The model downloads itself on first use into `~/.local/share/websdr/models/faster-whisper-<size>/` (`$WEBSDR_MODELS_DIR`).
  The download uses only the standard library: HTTP Range (resumable after a dropped connection or a restart), written to
  `*.part` and renamed when complete, size and SHA-256 checked against what Hugging Face announces. The Settings page shows a
  progress bar with MB, total and speed. It starts as soon as transcription is enabled, so the first call does not wait for it.
* **Offline**: the header shows *offline: model not available (retrying)*, recordings are kept with audio and status *model
  unavailable*, the setup retries every 60 s and, when the model is ready, the waiting recordings are transcribed automatically.
  *allow downloading* off forbids network use (a model already on disk still works).

**Model size** (Settings -> Transcription; `stt.model` in `settings.json`): `tiny` (~75 MB), `base` (~145 MB), **`small`** (~484 MB,
default), `medium` (~1.5 GB). Measured here (16-core desktop CPU, 4 threads, int8, a 6.9 s Spanish espeak-ng clip, clean and
with added noise, voice-band filtered, real-time factor = seconds of processing per second of audio):

| model | time | RTF | transcript of "Unidad dos a central, ¿me recibes? ..." (best of the four runs) |
|---|---|---|---|
| tiny | 0.4-0.5 s | 0.07 | "Unidad, mosa, central, mertido, estamos en el punto, en el centro, cambio y corto." |
| base | 0.7-0.9 s | 0.10-0.13 | "Unirás mos a central, me recibe, estamos en el punto de encuentro, cambio y corto." |
| small | 2.2 s | 0.33 | "Unidad, nosa central, me recibes, estamos en el punto de encuentro, cambio y corto." |
| medium | 6.2-7.4 s | 0.9-1.1 | "Unidad nosa central. ¿Me recibes? Estamos en el punto de encuentro. Cambio y corto." |

`small` is the default: clearly better than `base` on the noisy clips and three times faster than real time, so the queue keeps up.
`medium` is only about real time on this CPU (and is a 1.5 GB download): choose it on a fast machine if the traffic is sparse.
The test audio is unnatural synthetic speech, so these numbers rank the models but say little about real radio voices.

**Helping Whisper with radio audio**: the recording is resampled to 16 kHz mono, high/low cut to the voice band (150-3800 Hz,
zero-phase) and level-normalised before transcription; decoding is greedy at temperature 0 with *no* conditioning on
previous text and no timestamps; the **initial prompt** (Settings, editable, with *Restore default*) lists typical vocabulary
(PMR, "cambio y corto", "pan-pan", "mayday", "aeronave", ...) and biases spelling towards it. Language `auto` (detected on the
first 30 s; unreliable on short narrowband clips: choose `es` for Spanish traffic). Audio longer than 30 s is transcribed in
30 s windows. The runtime uses at most 4 threads and one worker thread with a bounded queue (default 16): when it cannot keep up
the **oldest** job is dropped and counted (shown in the header; the row says *skipped (busy)* and can be re-transcribed); the
scanner never waits.

* **Against hallucinations**: a voice gate before the model (30 ms frames: energy in 150-3800 Hz above the noise floor and spectral
  flatness < 0.45, at least 0.5 s voiced; noise, tones and CTCSS alone never reach Whisper) and a filter after it that discards
  empty text, known boilerplate ("Subtítulos realizados por...", "Gracias por ver", "Thanks for watching", [Música]...),
  repeated words / phrases, impossible characters per second and high no-speech probability with low confidence. Discarded
  text is kept in the row's reason. Confidence (mean token probability) and no-speech probability are stored; the *minimum
  confidence* setting hides low-confidence rows in the feed and the log (nothing is deleted).

## TETRA calls
The **TETRA tab owns the transcription of TETRA calls** (see `docs/tetra-transcript.md`): it saves every finished, non-encrypted call,
logs it in this app's store (`source=tetra`: timeslot, talkgroup GSSI, talker ISSI, carrier, time) and queues it on the **same** Whisper
service (one model in memory, one queue). The scanner only shows those rows (feed and log, marked TETRA, band filter *TETRA*); it
never reads the hub itself, so a call cannot be transcribed twice. The old *transcribe TETRA calls* switch of this app is gone.

Screenshots (demo): `img/scanner-feed.png`, `img/scanner-log.png`, `img/scanner-settings.png`, `img/scanner-advanced.png`, `img/scanner-narrow.png`.

## Demo mode
`websdr --demo [--demo-devices 3]`: six keyed (push-to-talk) NFM / AM carriers with speech-like audio on PMR446 and 121 MHz
(one with CTCSS 88.5 Hz, two weak ones) plus the analyzer's demo emitters, a fake transcriber and its own log directory.
`WEBSDR_SCANNER_DEMO_SPEED=3` shortens the pauses between transmissions.

## API
`GET api/status`, `GET/POST api/config` (returns the config, preset metadata with per-band cycle time, and the cycle estimate), `GET api/log` (`q freq_min freq_max freq tol day_from day_to min_conf source status with_text
limit offset order`), `GET api/log/<id>`, `GET api/audio/<id>.wav`, `DELETE api/log/<id>`, `POST api/log/delete {ids | filter}`,
`GET api/export.csv|json`, `POST api/transcribe {ids | pending}`, `GET api/stt`, `POST api/start|stop|purge`. WebSocket commands: `pause`, `resume`, `skip`, `monitor`, `lockout`. WebSocket protocol:
header of `websdr/apps/scanner/app.py`.

Licences: the Whisper weights are MIT (OpenAI), `ctranslate2` MIT, `tokenizers` Apache-2.0; no model is bundled, it is downloaded on first use.

## Limits and what is not verified
* **Validated** on synthetic signals (`--demo`, the tests) and, for Whisper, on espeak-ng speech FM-modulated into synthetic IQ
  through the whole path (scan -> record -> transcribe -> log) with the real `tiny`, `base`, `small` and `medium` models in the project
  venv. Presets are checked against the band plans in unit tests; the scan of a preset (marine duplex, airband AM, CB, SSB metering) was
  not run on signals other than PMR446-like synthetic carriers. **Not tested with a dongle**: real retune latency, gain / AGC,
  adjacent-channel splatter, DC spike, real NFM speech, real CTCSS, a real TETRA call. The automatic `pip install` repair was run for real
  only when the packages were already present (pip then does nothing); the download was tested against local servers (range, truncation,
  resume, checksum) and against Hugging Face for `small` and `medium`.
* **TETRA-style audio** (the same espeak-ng clip resampled to 8 kHz, published into the real `Hub`, saved by the TETRA transcript, queued
  on the shared service with the real model): `base` 0.9 s -> "Unirán los acentral, me recibes, estamos en el punto de entuento, cambio y
  corto." and `small` 2.4 s -> "Unidad nosa central, me recibes, estamos en el punto de encuentro, cambio y corto." (a call that arrived
  while the model was still loading waited as *unavailable* and was transcribed by itself once it was ready). It is clean synthetic speech,
  not the output of the real TETRA codec.
* Detection is energy-based: any carrier (beacon, repeater tail, interference) is a "transmission"; the voice gate only avoids
  sending non-speech to Whisper. The first ~20-60 ms of a transmission are lost (detection happens after the signal appears).
* Whisper on 8-16 kHz narrowband radio audio is much worse than on clean speech; short calls and jargon are often wrong.
* The single receiver stops scanning during a call; priority probing needs a retune and is blind to the current channel for ~0.3 s.
