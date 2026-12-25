# web-sdr

Multi-application web SDR for RTL-SDR dongles, HackRF One / Pro and ADALM-Pluto. A Python server and a browser (which can be on another machine):
the top menu switches between applications and only one of them uses the dongle at a time. Besides FM and TETRA it
includes LoRa, a spectrum analyzer, ADS-B, APRS and 433 MHz sensor decoding.

![A LoRaWAN packet: its place in the spectrum, its chirps with the value of each symbol, and what it says](docs/img/lora-packet.png)

* **FM**: listen to stations (WFM, NFM and AM) with a spectrum and waterfall like SDR#/SDR++, click or wheel tuning,
  markers and audio streamed to the browser over the network.
* **TETRA**: TETRA decoder (TMO/DMO) with call audio, per-channel buffers and rewind (see below), and a **Transcript** tab with what was said on each call (Whisper, `docs/tetra-transcript.md`).
* **LoRa**: development tool for LoRa/LoRaWAN: detects chirps and packets, estimates SF and bandwidth, shows the
  demodulated symbols, lists packets with metrics and can record IQ (see the LoRa section).
* **For AI assistants**: an MCP server lets Claude and others tune, wait for frames and measure, to test a device end to end over the air (see below).
* More applications in the future: each one implements `websdr.apps.base.SdrApp` (contract in `docs/websdr-spec.md`).

```bash
python3 -m venv .venv && .venv/bin/pip install -e .      # installs all Python dependencies
.venv/bin/websdr                       # with the dongle connected (needs rtl_tcp): http://localhost:8080/
.venv/bin/websdr --demo                # synthetic signals: try it without a radio
.venv/bin/websdr --host 0.0.0.0        # remote access: generates a token and prints it in the URL
# options: --port 8080  --token T  -d N (dongle index)  --open-app fm|tetra|lora|sweep|adsb|aprs|ism|scanner|sat|tx|ais|dmr|sonde|antennas
```

## Testing devices with an AI assistant (MCP)
While Claude Code programs a LoRa node or a 433 MHz sensor, it can flash it and check with WebSDR what the device really sends: it tunes the receiver, waits
for a frame that matches what it expects, and gets the payload, CRC, SNR and frequency error, or a hint of why nothing came. Start `websdr` and register it once
(the **🤖** button gives the exact command):

```bash
claude mcp add --scope user websdr -- /path/to/web-sdr/.venv/bin/websdr mcp
```

Tools for LoRa / LoRaWAN / Meshtastic, 433 sensors and unknown OOK / FSK, the spectrum, APRS, AIS, ADS-B, DMR and radiosondes. It cannot transmit, and it does not take a
receiver from another application without permission. Details: `docs/mcp.md`.

## What you need

| Need | What to do |
|---|---|
| Python >= 3.10 | `python3 -m venv .venv && .venv/bin/pip install -e .` installs everything Python needs from PyPI: numpy, scipy, aiohttp and, for the PMR Scanner's Whisper, `ctranslate2` and `tokenizers`. |
| The RTL-SDR tools (`rtl_tcp`, `rtl_sdr`, `rtl_test`) | **The only manual step**, and only with a real dongle: install your distribution's `rtl-sdr` package (e.g. `sudo apt install rtl-sdr`, `sudo dnf install rtl-sdr`) and, on Linux, make sure the kernel DVB driver does not grab the dongle (`rtl-sdr` ships the blacklist/udev rules in most distributions). Not needed for `--demo`. |
| HackRF One / Pro or ADALM-Pluto tools | Only if you use one of those radios: `hackrf` (`hackrf_info`, `hackrf_transfer`; the Pro needs a 2025 or later release) and/or `libiio-utils` (`iio_info`, `iio_attr`, `iio_readdev`). They are found and listed automatically; see `docs/radios.md`. |
| DMR and TETRA voice | Nothing: the decoders are prepared by themselves the first time. DMR compiles the bundled `mbelib`; TETRA downloads the ETSI codec and compiles it. If the computer has no C compiler (`gcc`, `clang`, `zig`), one is installed inside the Python environment with pip (`ziglang`, ~100 MB). Without a network the signalling is still decoded. |
| Less CPU (small computers) | Optional: with a C compiler (`gcc`, `clang`, `zig`) already installed, the heaviest loops are compiled by themselves the first time; without one the Python code does the same work. Together with `--max-rate`, see `docs/small-computers.md`. `WEBSDR_NATIVE=0` turns the C off. |

Everything else happens by itself the first time you use it, and always degrades gracefully offline: the Whisper model
(default `small`, ~480 MB, with a progress bar), satellite orbital data (CelesTrak, cached) and the OpenStreetMap map tiles
(the maps fall back to a lat/lon grid without network). Nothing is downloaded at startup; the only automatic install is a one-time `pip install` of `ctranslate2`/`tokenizers` if they are missing when you first enable transcription (`WEBSDR_STT_OFFLINE=1` forbids it; `WEBSDR_OFFLINE=1` forbids the downloads of the voice codecs).

FM uses `rtl_tcp` (with seamless tuning); TETRA starts its
own `rtl_sdr`; when you switch application the previous one releases the dongle. With a `--host` other than loopback,
access requires a token (`?token=...`, which is then kept in a cookie).

---

## FM radio: RDS (`/fm/`)
In WFM (channel width ≥ ~125 kHz) RDS is decoded automatically: station name (PS), Radio Text, PI, programme type, TP/TA and time. It is shown on the station card and used to name favourites.
- **USB / LSB** next to WFM / NFM / AM: phase-method single-sideband demodulation (default 2.4 kHz), 100 Hz / 10 Hz steps and a kHz readout with 1 Hz digits.
- **Rewind**: the tab keeps the IQ of the last N minutes of the captured span (default 5, set in *Hardware → Rewind buffer*; memory-mapped sparse file in `~/.cache/websdr/fm/`, deleted on exit; RAM for small sizes) and its spectrogram. Scroll or drag the waterfall back in time (time axis with clock time and `-mm:ss`), click a past signal to tune and hear it as it was (play / pause / ±10 s / loop), press **Go live** to return. Select a time range (drag, *Last 10 s/30 s/1 min*, *Here → now*) and **Save** the raw cu8 + `.json`, the channel IQ (complex float32 / cs16 + `.json`, or a 2-channel WAV) or the demodulated WAV. Details and limits: `docs/fm.md`. Try it: `websdr --demo --open-app fm`.

## Spectrum analyzer (`/sweep/`)
Sweeps the chosen range (up to 24–1766 MHz) by retuning the dongle as fast as possible. It shows the spectrum, a waterfall of sweeps and an activity map, and lists the detected signals (with CSV export and a "Listen in FM" button). Indicative performance: ~4 sweeps/s over 20 MHz, ~20 s per sweep over the full range.

## Scanner (`/scanner/`)
Scans channel lists (PMR446 by default; quick-scan chips for LPD433, CB, marine VHF, airband AM, amateur 2 m / 70 cm, FRS, ... that you switch on with one click and combine, plus your own ranges and channels in NFM / AM / WFM / USB / LSB) or sweeps a range, stops on every transmission, records it as a WAV and transcribes it with a **local** OpenAI Whisper model into a searchable SQLite log (time, frequency, mode, duration, SNR, transcript; CSV/JSON export, retention limits). With several receivers one keeps scanning while the others follow calls. The TETRA tab keeps its own **Transcript** of the calls using the same Whisper model (`docs/tetra-transcript.md`).
- Transcription needs nothing extra: `pip install -e .` brings the two small dependencies (`ctranslate2`, `tokenizers`), a missing one repairs itself, and the Whisper model (default `small`, selectable up to `medium`) downloads itself on first use with a progress bar; everything else is offline. Details, limits and a legal note: `docs/scanner.md`. Listening to and recording radio traffic is regulated: comply with local law.

## Several receivers at once
With several dongles, `websdr` manages a *pool*: each app requests a receiver and the platform allocates them (`--devices 0,1` to choose, `--demo-devices 3` to test without hardware).
- Several apps can run at the same time, each on its own dongle, and be seen together in a **split view** (2 or 4 panes) with mute, solo and left / right ear for each one; the ⋮ menu on each tab chooses the receiver or opens a second copy.
- The receivers panel gives each radio a name, its ppm correction and the range of its antenna, which the automatic choice takes into account. A ⚡ switch turns on the **bias tee** of an RTL-SDR, to power an LNA through the cable. An app can be **protected** so that no other takes its receiver. Everything is remembered by serial number. Details and API: `docs/receivers.md`.
- **Several apps on one receiver**: when one tuning covers them all they share it (for example APRS while you listen to the 2 m band) instead of taking it from each other. `--no-share` turns it off.
- **A wider band**: FM joins 2, 3 or 4 free receivers into 4, 6 or 8 MHz of spectrum.
- **Receivers on other computers**: `--remote host:port` or *＋ Remote* in the panel for `rtl_tcp`, and any radio that SoapySDR / SoapyRemote knows.
- **Analyzer:** splits the sweep across the free receivers (≈N× faster) and releases them if another app needs them; if the range fits within the receivers combined it switches to continuous mode (no sweeping); a free receiver can listen to a signal of your choice while the sweep continues.
- Many dongles share the serial number `00000001`: the order may change when you replug them (the panel warns about this).

## Telegram
The **✈** button sends every transcribed transmission (scanner, TETRA, DMR) to a Telegram channel of yours: a voice message with its text. Off until you give it a bot and a channel; see `docs/telegram.md`.

## AIS (`/ais/`), DMR (`/dmr/`), radiosondes (`/sonde/`) and antennas (`/antennas/`)
- **AIS**: ships on a map from the two marine channels at once (`docs/ais.md`).
- **DMR**: calls of both time slots, talkers, text messages and control signalling; voice through the bundled `mbelib`, compiled by itself the first time (`docs/dmr.md`).
- **Radiosondes**: position, height and weather data of the balloons on 400-406 MHz (`docs/radiosondes.md`).
- **Antennas**: dimensions, impedance, SWR and pattern of the usual designs for a frequency, cable losses, which antenna each receiver has, and a guided **field test** that measures the pattern and gain of real antennas with a known transmitter and compares them (`docs/antennas.md`).

## ADS-B (`/adsb/`), APRS (`/aprs/`) and 433 sensors (`/ism/`)
- **ADS-B** (1090 MHz, 2 MS/s): aircraft on a map with trails, range rings and a polar range plot; squawk 7500/7600/7700 alert. Set your position to decode with a single frame (local CPR).
- **APRS** (144.800 MHz in Europe): AFSK 1200 modem, stations on the map, TNC2 log, messages and weather; you can listen to the modem audio.
- **Transmit** (`/tx/`, HackRF One/Pro): signal generator (CW, tone, FM, sweep) and IQ file player (`.cs8/.bin/.cu8/.cs16/.cf32`, GNSS L1 preset for cable-connected lab tests) behind explicit licence / legislation / conducted-test confirmations, exclusive radio lease, STOP button and a local transmission log with CSV export, plus **IQ capture, library, trim and replay** (capture a 433/868 MHz burst from any receiver, auto-trim it, replay it with a HackRF, resampled to a valid TX rate); tested only against stand-in tools, see `docs/tx.md`.
- **433 sensors**: a pure-Python port of the rtl_433 protocol library (395 protocols: weather stations, TPMS, remotes, meters, alarms…, see `docs/rtl433-port.md`) and a pulse analyzer for unknown signals.
- **LoRa → Chirps**: high-resolution spectrogram of the packet (preamble, sync, header, payload) with the ideal chirp overlaid and a dechirp mode.
The map uses OpenStreetMap tiles when there is internet access (they can be disabled); offline a grid is shown.

## LoRa (`/lora/`)

One LoRa channel (125, 250 or 500 kHz) within the captured spectrum, or every channel of a LoRaWAN plan at once (below)
(RTL-SDR: max. 2.4 MS/s, 8 bits). The channel is mixed,
filtered and decimated to 2×BW, and a detector tries SF7..SF12 by demodulating with an inverse chirp; only the correct SF
gives a stable peak (peak/mean ratio). All clients share the chosen channel.

* Controls: presets (EU868, EU433, US915 sub-band 2, Meshtastic LongFast), frequency, BW, automatic or fixed SF,
  sync word and gain. Clicking or dragging on the spectrum moves the channel.
* **All EU868 channels** (button, or the first group of the preset list; also US915 / AU915 sub-bands, AS923, KR920, IN865,
  EU433): 867.1–868.5 MHz at once, every SF in every channel, like a gateway. A LoRa signal can be 20 dB below the noise, so
  the level is not used: each channel is correlated with the chirp of each SF all the time, a preamble is the same peak in 4
  of 5 consecutive symbols, and each one gets its own demodulator, starting from samples already received. Frames in different
  channels or SFs at the same time are all received. Uplink, downlink (inverted IQ) or both; the views follow the channel
  with activity, or stay on the one you click. Limits: 125 kHz channels only (not the 250 kHz SF7 of EU868), the capture needs
  1.92 MS/s, and RX2 (869.525 MHz) does not fit with the lower channels: use the `EU868-RX2` plan (868.1, 868.3, 868.5 and
  869.525 MHz). In simulation it decodes as far below the noise as the single-channel receiver; not measured on the air.
* Views: spectrum and waterfall of the capture, channel waterfall (chirps appear as diagonals), live symbols
  (per-window demodulation, not aligned to the symbol), score bars per SF, CFO and noise, and "Try bandwidths".
* Packets: table with SNR/RSSI/CFO/airtime/CRC and a LoRaWAN summary (no MIC or decryption); the detail view shows
  header, payload, symbols and per-symbol spectra. API: `GET /lora/api/packets[?format=csv]`,
  `/lora/api/packets/<id>/symbols.json`, `/lora/api/status`.
* Tools: IQ recording to `.cu8` (up to 20 s, download from `/lora/api/capture/<n>.cu8`; read it with `rtl_sdr`-compatible
  tools or GNU Radio), airtime calculator, duty cycle over the last minute and per-channel occupancy.
* Try it without a radio: `websdr --demo --open-app lora` (packets at 868.1 SF7, 868.3 SF9, 868.5 SF12 and, about 10 dB below the noise, 867.7 SF10).
* **Debug panel** (LoRaWAN / Meshtastic, see `docs/lora-debug.md`): layered packet breakdown (PHY → MAC → payload) with a
  field-highlighted hex view, LoRaWAN MIC check + FRMPayload decryption with your keys (pure-Python AES, keys stay in
  localStorage and server memory), FCnt tracking, MAC commands, regional plans; Meshtastic presets/slots, default-key
  and custom-PSK decryption, protobuf decoding and a mesh view; PHY overrides (inverted IQ, implicit header, LDRO),
  "decode with other settings", auto-try sweep and JSON / hex / cu8 export. Demo: 867.5 MHz (LoRaWAN, demo keys) and
  869.525 MHz (Meshtastic LongFast). Not verified against real over-the-air traffic.

## Satellites (`/sat/`)
Pass prediction for your position (own SGP4, TLEs from CelesTrak cached on disk, usable offline), polar sky plot, ground track and Doppler curve; **Doppler-tracked reception with retuning** and decoders for **SSTV** (ISS amateur slow-scan TV on 145.800 MHz: Robot, Martin, Scottie, PD modes), **NOAA APT** (A/B channels, telemetry, false colour) and **Meteor LRPT** (via `websdr/apps/sat/lrpt/`); a scheduler records and decodes every good pass by itself and a gallery keeps the images. NOAA-15/18/19 were decommissioned in 2025 and may be silent; Meteor-M2-3/-4 move between 137.1 and 137.9 MHz (editable). The position stays in your browser and this server. Verified with synthetic signals only, not on real passes. `websdr --demo --open-app sat` plays a synthetic pass in under a minute. Details and limits: `docs/satellites.md`.

---

## Meteor-M LRPT decoder (library, `websdr/apps/sat/lrpt/`)
Pure numpy/scipy decoder for the Meteor-M weather-satellite images at 137.1 / 137.9 MHz: streaming IQ (144 kS/s - 1 MS/s) →
RRC / carrier / timing recovery (QPSK and OQPSK, ±8 kHz Doppler) → soft Viterbi → ASM sync → Reed-Solomon → VCDU/packets →
8x8 DCT images per channel (APID 64-69) with RGB composites. `LrptDecoder(fs).feed(iq)`, `.images()`, `.status()`,
`.composite(r,g,b)`, `decode_file()`. Runs ≥1.5x realtime on one core. Decodes a real Meteor-M2 soft-symbol recording into a recognisable picture and reproduces
SatDump's images from its CADU frames, but has **not been tried on a live RF pass or recorded IQ**: `docs/lrpt.md` lists what is
and is not verified.

# TETRA (`tetra-sdr`)

A simple TETRA decoder for RTL-SDR (trunked mode **TMO** and direct mode **DMO**), intended for testing with your own
handheld radio. It is a Python port of the decoder in
[vgpastor/SDR-Tetra-Plugin](https://github.com/vgpastor/SDR-Tetra-Plugin) (MIT), which in turn is based on the
rtl-sdr.ru plugin, but without needing Windows or SDR#.

## Installation

All you need is Python 3.10+ and the `rtl_sdr` program (package `rtl-sdr`, which already includes the driver).
Everything else is installed with pip inside a virtual environment, without touching the system:

```bash
cd ~/Proyectos/web-sdr
python3 -m venv .venv && .venv/bin/pip install -e .      # installs numpy and scipy
.venv/bin/tetra-sdr selftest                             # must print PASS twice (no radio needed)
```

**Voice** (`--audio`, or the TETRA tab) uses the ETSI ACELP speech codec. It is not distributed with the program:
the first time it is needed (or with `tetra-sdr setup-codec`) it is downloaded from etsi.org,
its MD5 is checked, it is adapted to 64 bits in Python (no `patch` or `git` needed) and compiled with whatever C compiler
is available (`gcc`, `clang` or `zig cc`, installed with pip if there is none), into `~/.cache/tetra-sdr`.
To play the audio it uses `sounddevice` if installed (`pip install sounddevice`) or, otherwise, the system
player (`paplay`, `aplay`, `ffplay`, `afplay` or PowerShell). Without a player, `--save-audio DIR` saves WAV files.

## Usage

```bash
# 1. Decode a known frequency (MHz)
tetra-sdr live -f 392.1

# 2. Unknown frequency: look for narrow signals in a band and try to decode them
tetra-sdr scan 380 400 --decode

# 3. Decode an IQ recording (SDR#/SDR++ .wav, rtl_sdr .cu8, .cs16, .cf32)
tetra-sdr file capture.wav --offset 0
tetra-sdr file capture.cu8 --rate 2048000 --offset 250000

# 4. Listen to voice calls (and/or save them as WAV)
tetra-sdr live -f <MHz> --audio
tetra-sdr live -f <MHz> --audio --save-audio calls/

# Useful: --log file.txt  --json events.jsonl  -g 30 (gain in dB)  -p 12 (dongle ppm)
```

`--offset` is the distance in Hz between the centre of the recording and the TETRA channel. In `live` mode the tuner is set
250 kHz below the channel to avoid the RTL-SDR DC spike, and this is corrected automatically.

### What you will see

| Line | Meaning |
|---|---|
| `TMO sync MCC=.. MNC=.. CC=..` | A trunked TETRA network is present; gives country, network and colour code |
| `SYSINFO DL xxx MHz LA=..` | Cell data: main carrier, location area, encryption, services |
| `D-SETUP call=.. group/dest=.. from=..` | Call start (group / source ISSI, clear or encrypted) |
| `D-TX-GRANTED`, `D-RELEASE` | Who is talking and end of call |
| `SDS A -> B "text"` | Short text messages |
| `DMO sync ...` / `DM-SETUP from X to Y` | Handheld in direct mode: source/destination ISSI, network, encryption |
| `voice TN1 usage 5: 3.2 s` | A decoded voice call (with `--audio`); a high `% bad frames` means encrypted or weak signal |
| `traffic channel` | Voice/data slot (not decoded without `--audio`) |

On exit (Ctrl-C) a summary of the network and the addresses heard is printed.

## Testing your handheld radio

* **Direct mode (DMO)**: the handheld only transmits when you press PTT. Run `tetra-sdr live -f <its frequency>`, press PTT
  a couple of metres away and you will see `DMO sync` and `DM-SETUP from <your ISSI>`. A low `-g` (10-20 dB) avoids overloading the receiver.
* **Trunked mode (TMO)**: if the handheld is registered on a network, the base station's control channel is
  decoded with `live` or `scan --decode` (the base transmits continuously, it needs ~1 s to sync).

## Web interface

A web application (server + browser) to see what happens on each channel, listen to calls and rewind in time.
The browser can be on another machine: the audio travels over WebSocket as 8 kHz PCM and is played with WebAudio.

```bash
tetra-sdr web -f <MHz>                 # real radio, opens http://localhost:8080/
tetra-sdr web --demo                    # simulated calls: try the interface without a radio or codec
tetra-sdr web --file capture.cu8 --rate 1800000 --offset 250000   # plays back a recording in real time
# options: --port 8080  --retention-min 30  --speed 2 (--file/--demo only)  -g 30  -p 12
```

**What it does**

* **Channels**: each timeslot of the carrier (`TS1`..`TS4`) is a channel with its own audio history. If the decoder
  identifies the call (D-SETUP with an assigned channel), it shows the group (GSSI) and who is talking (ISSI), and whether it is encrypted.
* **Buffer**: the server keeps the last `--retention-min` minutes (30 by default) of decoded audio for each channel;
  silences take no memory. Encrypted or too weak calls appear on the timeline but without audio.
* **Rewind**: each browser has its own listening cursor on each channel. You can jump back, move the cursor on the
  timeline, return to live or pause without affecting other clients.
* **Channel switching without losing anything**: while you listen to channel A, B keeps being recorded. When you switch to B it plays
  from where you left it, skipping silences, until it reaches live.
* **Auto mode**: if the current channel has been silent for N seconds, it jumps by itself to another channel that has
  unheard audio (the oldest first).

**Remote access**

* By default it only listens on `127.0.0.1`. To open it to the network: `--host 0.0.0.0`. In that case a token is
  **mandatory**: if you do not pass `--token`, one is generated at startup and the full URL is printed (`http://<ip>:8080/?token=...`).
  With any `--token`, all routes (page, WebSocket, API) require it, either as a parameter or as a cookie.
* The token travels in clear text over HTTP. Outside a trusted network, put it behind a reverse proxy with TLS
  (nginx, Caddy, Traefik…) that also forwards the WebSocket (`/ws`), or use a tunnel (SSH `-L 8080:localhost:8080`,
  WireGuard, Tailscale). Use HTTPS for the browser when accessing through a public URL.
* Remember that listening to or relaying other people's communications may be illegal; expose the service only to those who should have access.

**API** (useful for scripts): `GET /api/state` (state as JSON) and `GET /api/wav?channel=TS2&start=T&end=T` (WAV of the
interval, without silences; `T` in Unix seconds). The full protocol is in `docs/web-spec.md`.

**Limits**

* One carrier per instance (the channels are the 4 timeslots); for several carriers you need to run several instances.
* Voice is decoded per transmission (PTT) incrementally: it arrives ~1 s behind the air, and transmissions
  longer than 25 s are split into chunks (a small gap may be audible).
* Audio and history live in memory: they are lost when the server restarts. There is a single audio stream per client.
* While the ETSI codec is being prepared (first time only), or if it cannot be downloaded, the web interface only works with signalling.
* The call identification for each slot is an estimate based on the channel assigned in the D-SETUP; if the start
  of the call was not heard, the channel is shown without group or speaker.

## Verification done and limits

* The full chain (π/4-DQPSK demodulation, synchronisation by training sequences, descrambling, deinterleaving,
  RCPC Viterbi, CRC, AACH, MAC/LLC/MLE/CMCE, text SDS) was tested with a synthetic TMO and DMO signal
  (`tetra-sdr selftest`, `pytest`): it decodes down to ~9 dB SNR in the channel, with ±2.5 kHz frequency error
  and ±100 ppm clock drift.
* **It has not been tested with a real signal or with the dongle connected** on this machine; the DMO decoder
  in particular has only been validated against synthetic frames.
* **Voice**: with `--audio` it is decoded with the ETSI reference codec. The full chain is validated with
  audio encoded by the ETSI encoder and passed through the synthetic radio (correlation 0.92 with the original). **It has not been
  tested with a real call**. Audio is played at the end of each transmission (PTT), not live.
  Only full traffic slots are decoded (not those carrying stolen signalling).
* **Encrypted traffic**: it is detected and marked `ENCRYPTED`; it is not decrypted.
* Hard decision (no soft decision), so it needs somewhat more signal than a commercial decoder.

## License

web-sdr is free software under the **GNU General Public License, version 3 or (at your option) any later version**
(see [LICENSE](LICENSE)). Third-party work it is based on, with its own licenses and credits, is listed in
[NOTICE.md](NOTICE.md); the MIT notice of the original SDR-Tetra-Plugin is kept in `LICENSES/`.

## Legal

Use it with your own equipment or on networks you have permission for. Listening to or decoding other people's
communications, especially encrypted ones, is illegal in many countries; check the local regulations.

## Structure

```
tetra_sdr/phy.py      IQ -> 72 kHz -> RRC filter -> burst detection (STS/NTS) -> dibits
tetra_sdr/coding.py   scrambler, interleaver, puncturing, Viterbi, CRC, RM(30,14)  (+ encoders for tests)
tetra_sdr/mac.py      table-driven MAC / LLC / MLE / CMCE / SDS parser
tetra_sdr/decoder.py  state machine: sync, AACH, logical channels, events
tetra_sdr/codec.py    downloads/compiles the ETSI voice codec and runs it
tetra_sdr/voice.py    groups traffic bursts into transmissions, decodes, plays / saves WAV
tetra_sdr/synth.py    synthetic TETRA signal generator (selftest)
tetra_sdr/cli.py      live | scan | file | web | selftest
tetra_sdr/web/        aiohttp server (hub, per-channel buffers, WebSocket) and static UI
websdr/device.py      dongle (rtl_tcp), synthetic demo device and DeviceManager (one owner at a time)
websdr/dsp.py         IQ conversion and FIR decimation shared by devices and apps
websdr/settings.py    names, corrections and choices of the receivers (~/.config/websdr/receivers.json)
websdr/server.py      web shell: app menu, /api/apps, /api/device, /api/ws, single token
websdr/cli.py         `websdr` command
websdr/apps/          applications: base.py (SdrApp), fm/ (FM), tetra/ (wraps tetra_sdr.web), lora/, sweep/, adsb/, aprs/, ism/, sat/, tx/ (transmit; backend in websdr/tx_backend.py)
```
